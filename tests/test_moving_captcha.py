"""Turns that go to the next account at a captcha or a block (QWEN_PROXY_ROTATE_CAPTCHA, the ``block`` event, breaker.py):
the real transport and captcha code over one fake Chrome per account. Not here: whether a real Qwen has a parked turn."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from account_fakes import ID_A, ID_B, browser_account, configure
from code_fakes import stream_of
from qwen_proxy import breaker, browser, captcha, cdp, phone_alert, waits
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.breaker import BREAKER, Breaker
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.contracts import completion_path
from qwen_proxy.errors import CaptchaRequired, WafBlocked
from qwen_proxy.server import eventlog, moving, shared
from qwen_proxy.settings import Settings
from test_account_groups import group, use
from test_accounts_server import CHAT, sent, world  # noqa: F401 (fixture)
from test_b_browser import CHALLENGE, FakeChrome, Resp, fast, quiet_captcha  # noqa: F401 (autouse fixture)
from test_b_captcha import FakePage
from test_code_empty import empty_raw
from test_code_wiring import code, fake  # noqa: F401 (fixtures)
from test_integration_chat import fresh_state, qwen_sse  # noqa: F401 (autouse fixture)
from test_moving import BOTH, error, said, talk, web
from test_moving_start import until

NEW, POST = "/api/v2/chats/new", "/api/v2/chat/completions"
LIMITED = Resp(status=429, text=json.dumps({"success": False, "data": {"code": "quota_exhausted", "details": "The limit."}}))
SECONDS = 0.5  # stands for the 3 minutes


def minutes(monkeypatch, seconds: float) -> None:
    """How long the three minutes are."""
    monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", seconds)


@pytest.fixture
async def office(world, monkeypatch):  # noqa: F811
    """work, then home; ``alerts``: the phone alerts that went out."""
    group(world, Group("office", (ID_A, ID_B), other_projects=True))
    world.alerts = []
    monkeypatch.setattr(phone_alert, "schedule", lambda *about: world.alerts.append(1))
    minutes(monkeypatch, SECONDS)
    monkeypatch.setattr(captcha, "_KEEP_POLL", 0.005)
    monkeypatch.setattr(captcha, "solve_attempts", lambda: 0)
    use(rotate=True, rotate_captcha="now")
    for config in world.configs:
        RUNTIMES.web(config)                                                          # so that their state can be watched
    return world


def challenged(chrome, path: str = NEW, *, kind: str = "puzzle") -> None:
    """Qwen's firewall answers instead of Qwen, and the page shows a captcha, until :func:`solve`."""
    real = chrome.routes[path]

    def answer(args):
        if chrome.tab().captcha is None and not getattr(chrome, "met", False):
            chrome.met = True
            chrome.tab().captcha = kind
        if chrome.tab().captcha is None:
            return real(args)
        return Resp(ct="text/html", text=CHALLENGE, chunks=[CHALLENGE])

    chrome.routes[path] = answer


def parked(chrome) -> None:
    """The message was posted, nothing came back, and a captcha is there: Qwen may have it."""
    real = chrome.routes[POST]

    def answer(args):
        reply = real(args)
        chrome.tab().captcha = "puzzle"
        reply.parked = True
        return reply

    chrome.routes[POST] = answer


def solve(chrome) -> None:
    chrome.tab().captcha = None


async def ask(world, *turns: str, stream: bool = False):  # noqa: F811
    return await world.http.post(CHAT, json={"model": "qwen4-max", "stream": stream, "messages": talk(*(turns or ("hi",)))})


def asking(world, *turns: str, stream: bool = False) -> asyncio.Future:  # noqa: F811
    return asyncio.ensure_future(ask(world, *turns, stream=stream))


def row() -> dict:
    return eventlog.REQUESTS.recent()[0].as_dict()


# -- never ---------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("ends", ["solved", "nobody"])
@pytest.mark.parametrize("path", [NEW, POST])
async def test_never_waits_in_place_as_without_a_group(office, path, ends, stream):
    use(rotate=True)
    challenged(office.a, path)
    turn = asking(office, stream=stream)
    await until(lambda: office.alerts == [1] and web(ID_A).captcha.pending)
    assert web(ID_A).captcha._keeper is None
    if ends == "solved":
        solve(office.a)
        assert said(await turn) == "same answer" and sent(office) == (0, 1, 0)
    else:
        assert error(await turn)["code"] == "captcha_required"
        assert not web(ID_A).captcha.pending                                          # as it always was
    assert office.b.created == [] and "moves" not in row() and not BREAKER.open


# -- now -----------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("path", [NEW, POST])
async def test_now_leaves_at_once_and_the_captcha_stays_open(office, path, stream, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    minutes(monkeypatch, 4.0)
    challenged(office.a, path)
    assert said(await ask(office, "1", stream=stream)) == "same answer"
    assert sent(office) == (0, int(path == POST), 1) or sent(office) == (0, 0, 1)
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"]) == (ID_A, ID_B, "captcha") and move["ms"] < 3500
    state = web(ID_A).captcha
    assert state.pending and office.alerts == [1]
    # The next turns send nothing into the captcha, and alert nobody again.
    asked = len(office.a.requests("/api/v2/chat"))
    for n in range(2):
        assert said(await ask(office, f"other {n}", stream=stream)) == "same answer"
    assert len(office.a.requests("/api/v2/chat")) == asked and office.alerts == [1] and state.count == 1
    [shown] = (await office.http.get("/health")).json()["rotation"]["captchas"]
    assert shown["account"] == ID_A and shown["waiting"] == 0
    await until(lambda: "was not solved in time" in caplog.text)
    assert state.pending                                                              # it stays open after the 3 minutes
    solve(office.a)
    await until(lambda: not state.pending)
    assert state.last_outcome == "solved"
    before = len(office.a.sent)
    assert said(await ask(office, "after", stream=stream)) == "same answer" and len(office.a.sent) == before + 1


@BOTH
async def test_now_with_nobody_to_take_the_turn_waits_for_the_person(office, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    office.b.routes[NEW] = LIMITED
    office.a.routes[NEW], real = LIMITED, office.a.routes[NEW]
    await ask(office)                                                                 # both are known to be limited...
    web(ID_A).usage.clear()                                                           # ...and the first one works again
    office.a.routes[NEW] = real
    challenged(office.a)
    turn = asking(office, stream=stream)
    await until(lambda: web(ID_A).captcha.pending)
    second = asking(office, "second", stream=stream)
    await asyncio.sleep(0.05)
    assert not turn.done() and not second.done()
    solve(office.a)
    assert said(await turn) == said(await second) == "same answer" and office.b.sent == []


# -- wait ----------------------------------------------------------------------------------------------


@BOTH
async def test_wait_shares_the_captcha_and_goes_on_there_when_it_is_solved(office, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha="wait")
    challenged(office.a)
    first = asking(office, "1", stream=stream)
    await until(lambda: web(ID_A).captcha.pending)
    asked = len(office.a.requests(NEW))
    others = [asking(office, f"{n}", stream=stream) for n in range(2, 5)]
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 3)
    assert len(office.a.requests(NEW)) == asked                                       # nothing is sent into the captcha
    solve(office.a)
    assert [said(r) for r in await asyncio.gather(first, *others)] == ["same answer"] * 4
    assert sent(office) == (0, 4, 0) and office.b.created == [] and office.alerts == [1]


@BOTH
async def test_wait_runs_out_for_all_together_and_later_turns_go_at_once(office, stream, monkeypatch):
    """Only the captcha's own clock is moved. A turn with a wait of its own would still wait for three real minutes."""
    minutes(monkeypatch, 180.0)
    use(rotate=True, rotate_captcha="wait")
    challenged(office.a)
    state, gone = web(ID_A).captcha, 0.0
    monkeypatch.setattr(state, "_clock", lambda: time.time() + gone)
    turns = [asking(office, "1", stream=stream)]
    await until(lambda: state._keeper)
    gone = 100.0
    turns.append(asking(office, "2", stream=stream))
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    await asyncio.sleep(0.6)                                                          # they look every 0.25 s
    assert not any(turn.done() for turn in turns) and office.b.created == []
    gone = 181.0
    async with asyncio.timeout(30):
        assert [said(r) for r in await asyncio.gather(*turns)] == ["same answer"] * 2
        assert sent(office) == (0, 0, 2) and state.pending and office.alerts == [1]
        assert said(await ask(office, "3", stream=stream)) == "same answer" and sent(office) == (0, 0, 3)
    # The one that moved stays where it went.
    solve(office.a)
    await until(lambda: not web(ID_A).captcha.pending)
    assert said(await ask(office, "1", "same answer", "more", stream=stream)) == "same answer" and len(office.b.sent) == 4


async def test_a_turn_that_meets_the_captcha_later_waits_only_for_what_is_left(monkeypatch):
    """It was already under way when the captcha appeared, so it did not wait with the others before it was sent."""
    use(rotate=True, rotate_captcha="wait")
    page, state, gone = FakePage(["puzzle"]), captcha.CAPTCHA, 0.0
    monkeypatch.setattr(state, "_clock", lambda: time.time() + gone)

    async def wait() -> None:
        captcha.LEAVES.set(lambda posting: "wait")
        with pytest.raises(CaptchaRequired):
            await captcha.wait_for_human(page, timeout=180.0)

    first = asyncio.create_task(wait())
    await until(lambda: state._keeper)
    gone = 100.0
    second = asyncio.create_task(wait())
    await until(lambda: state._waiters == 3)
    await asyncio.sleep(0.6)
    assert not first.done() and not second.done()
    gone = 181.0
    async with asyncio.timeout(30):
        await asyncio.gather(first, second)
    state.forget()


@BOTH
async def test_an_account_whose_chrome_does_not_come_up_is_nobody_to_leave_to(office, stream, monkeypatch):
    monkeypatch.setattr(shared, "START_SECONDS", 0.3)
    minutes(monkeypatch, 30.0)
    go_on, real = asyncio.Event(), cdp.probe

    async def probe(port, *args):
        return await real(port, *args) if go_on.is_set() or port != office.b.port else None

    async def launch(**kwargs):
        await go_on.wait()
        return "process"

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", launch)
    monkeypatch.setattr(cdp, "_terminate", lambda proc: None)
    made, office.a.routes[NEW] = office.a.routes[NEW], LIMITED
    try:
        assert error(await ask(office, "1", stream=stream))["code"] == "quota_exhausted"
        await until(lambda: shared.STARTS.health()[0]["seconds"] > 0.3)
        web(ID_A).usage.clear()
        office.a.routes[NEW] = made
        challenged(office.a)
        turn = asking(office, "2", stream=stream)
        await until(lambda: web(ID_A).captcha._keeper)
        await asyncio.sleep(0.5)
        assert not turn.done()                                                        # the person is all it has
        solve(office.a)
        assert said(await turn) == "same answer" and sent(office) == (0, 1, 0)
    finally:
        go_on.set()


@BOTH
async def test_a_client_that_leaves_the_wait_leaves_nothing_but_the_captcha(office, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha="wait")
    challenged(office.a)
    turns = [asking(office, "1", stream=stream)]
    await until(lambda: web(ID_A).captcha._keeper)                                    # from the alert on it is the person's
    turns.append(asking(office, "2", stream=stream))
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    for turn in turns:
        turn.cancel()
    await asyncio.gather(*turns, return_exceptions=True)
    [shown] = shared.health()["captchas"]
    assert shown["waiting"] == 0 and web(ID_A).captcha._waiters == 1                   # the one that keeps it
    assert len(moving.HOMES) == 0 and web(ID_A).turns.health()["active"] == 0 and office.b.created == []
    solve(office.a)
    await until(lambda: not web(ID_A).captcha.pending)
    assert web(ID_A).captcha._keeper is None and web(ID_A).captcha._waiters == 0


def numbers(monkeypatch, *, whole: float = 60.0, person: float = 60.0, move: float = 0.0, used: float = 0.0) -> None:
    """The request's time (waits.py), of which ``used`` is gone before the captcha."""
    for name, value in (("WHOLE", whole), ("STREAM", whole), ("PERSON", person), ("MOVE", move)):
        monkeypatch.setattr(waits, name, value)
    real = waits.begin

    def begin(stream: bool, **how) -> None:
        real(stream, **how)
        waits._CLOCK.get().until -= used

    monkeypatch.setattr(waits, "begin", begin)


@BOTH
@pytest.mark.parametrize(("used", "waited"), [(0.0, 3.0), (1.5, 1.5), (4.0, 0.0), (60.0, 0.0)])
async def test_the_wait_for_the_person_leaves_time_to_move(office, used, waited, stream, monkeypatch):
    """Two turns: the second needs time to wait for the scout. With nothing left it moves alone."""
    use(rotate=True, rotate_captcha="wait")
    minutes(monkeypatch, 30.0)
    numbers(monkeypatch, whole=23.0, move=20.0, used=used)
    challenged(office.a)
    began = time.monotonic()
    turns = [asking(office, "1", stream=stream)]
    await until(lambda: web(ID_A).captcha.pending)
    if used < 23.0:
        turns.append(asking(office, "2", stream=stream))
    assert [said(r) for r in await asyncio.gather(*turns)] == ["same answer"] * len(turns)
    assert waited * 0.9 <= time.monotonic() - began < waited + 12 and sent(office) == (0, 0, len(turns))
    assert web(ID_A).captcha.pending


@BOTH
async def test_an_account_that_runs_is_used_with_no_time_left(office, stream, monkeypatch):
    use(rotate=True, rotate_captcha="wait")
    minutes(monkeypatch, 30.0)
    numbers(monkeypatch, whole=1.0)
    challenged(office.a)
    assert said(await ask(office, stream=stream)) == "same answer" and sent(office) == (0, 0, 1)


@BOTH
@pytest.mark.parametrize("move", [12.0, 0.0])
async def test_the_time_kept_is_enough_to_start_the_next_chrome(office, move, stream, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    use(rotate=True, rotate_captcha="wait")
    minutes(monkeypatch, 30.0)
    numbers(monkeypatch, whole=move + 1.0, move=move)
    real, up = cdp.probe, False

    async def probe(port, *args):
        return await real(port, *args) if up or port != office.b.port else None

    async def launch(**kwargs):
        nonlocal up
        await asyncio.sleep(1.0)
        up = True
        return "process"

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", launch)
    monkeypatch.setattr(cdp, "_terminate", lambda proc: None)
    challenged(office.a)
    reply = await ask(office, stream=stream)
    if move:
        assert said(reply) == "same answer" and sent(office) == (0, 0, 1)
    else:                                                                             # the client and the log hear why
        told = error(reply)
        assert told["code"] == "captcha_required" and "home could not be started: no time left" in told["message"], told
        assert "failed" not in told["message"] and "no time left to start home" in caplog.text
        assert office.b.sent == []


async def test_the_time_at_a_captcha_is_counted_although_the_turn_is_out(monkeypatch):
    async def wait(page, **more):
        await asyncio.sleep(0.2)

    async def run():
        waits.begin(False)
        with waits.answering():
            await BrowserTransport(Settings(), port=9399)._human(None, seen=True)
            return waits.left(), waits.person_left()

    monkeypatch.setattr(browser, "wait_for_human", wait)
    left, person = await asyncio.create_task(run())
    assert left < waits.WHOLE - 0.1 and person < waits.PERSON - 0.1


# -- what changes while a turn waits --------------------------------------------------------------------


def edit(office, how: str) -> str:
    """The person changes accounts.json; what the client then hears."""
    a, b = office.configs
    if how == "disabled":
        configure(browser_account(ID_A, "work", office.a.port, enabled=False), b,
                  groups=(Group("office", (ID_A, ID_B), other_projects=True),))
        return "account work was disabled while the turn waited"
    if how == "taken out":
        configure(a, b, groups=(Group("office", (ID_B,), other_projects=True),))
        return "account work was taken out of group office while the turn waited"
    configure(a, b)
    return "group office was removed while the turn waited"


@BOTH
@pytest.mark.parametrize("how", ["disabled", "taken out", "deleted"])
async def test_the_turns_own_account_that_left_while_it_waited_behind_its_captcha_gets_nothing(office, how, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha="wait", project_header=True, projects_allowed=("work",))
    challenged(office.a)
    first = asking(office, "1", stream=stream)
    await until(lambda: web(ID_A).captcha._keeper)
    second = asyncio.ensure_future(office.http.post(CHAT, headers={"X-Qwen-Project": "work"}, json={
        "model": "qwen4-max", "stream": stream, "messages": talk("2")}))
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    asked = [len(office.a.requests(path)) for path in (NEW, "/api/v2/projects")]
    why = edit(office, how)
    solve(office.a)
    found = error(await second)
    assert (found["code"], found["message"]) == ("account_disabled", why)
    assert [len(office.a.requests(path)) for path in (NEW, "/api/v2/projects")] == asked and sent(office) == (0, 0, 0) and office.b.created == []


@BOTH
@pytest.mark.parametrize("mode", ["never", "wait"])
@pytest.mark.parametrize("path", [NEW, POST])
async def test_the_turn_that_met_the_captcha_does_not_go_out_again_there_either(office, mode, path, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha=mode)
    challenged(office.a, path)
    turn = asking(office, stream=stream)
    await until(lambda: web(ID_A).captcha.pending and office.alerts)
    asked = len(office.a.requests(path))
    why = edit(office, "disabled")
    solve(office.a)
    assert error(await turn)["message"] == why
    assert len(office.a.requests(path)) == asked and sent(office) == (0, 0, 0) and office.b.created == []


# -- turns and requests that cannot move ------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["now", "wait"])
async def test_a_turn_in_a_stream_qwen_code_began_waits_for_the_person_as_without_a_group(office, fake, code, mode, monkeypatch):  # noqa: F811
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha=mode, code_mode="prefer")
    group(office, Group("office", (ID_A, ID_B), code=(DEFAULT,), other_projects=True))
    fake.chat = [stream_of(empty_raw("reasoning only")), stream_of(empty_raw("reasoning only"))]
    challenged(office.a)
    turn = asking(office, stream=True)
    await until(lambda: office.alerts or turn.done())
    await asyncio.sleep(0.5)
    assert not turn.done() and web(ID_A).captcha.pending and web(ID_A).captcha._keeper is None
    solve(office.a)
    reply = await turn
    assert len(fake.chat_bodies) == 2 and "same answer" in reply.text and '"error"' not in reply.text, reply.text
    assert sent(office) == (0, 1, 0) and office.b.created == [] and not web(ID_A).captcha.pending


@BOTH
@pytest.mark.parametrize("mode", ["now", "wait"])
@pytest.mark.parametrize("why", ["named", "alone", "off"])
async def test_a_request_that_cannot_move_leaves_the_captcha_as_without_a_group(office, why, mode, stream):
    use(rotate=why != "off", rotate_captcha=mode)
    if why == "alone":
        group(office, Group("office", (ID_A,), other_projects=True))
    challenged(office.a)
    reply = await office.http.post(CHAT, headers={"X-Qwen-Account": "work"} if why == "named" else {}, json={
        "model": "qwen4-max", "stream": stream, "messages": talk("hi")})
    state = web(ID_A).captcha
    assert error(reply)["code"] == "captcha_required" and "was not solved within" in error(reply)["message"]
    assert not state.pending and state._keeper is None and office.b.created == [] and office.alerts == [1]


# -- never twice ---------------------------------------------------------------------------------------


@BOTH
async def test_a_client_that_leaves_before_the_alert_leaves_the_next_turn_to_find_the_captcha(office, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha="wait")
    challenged(office.a)
    there, go_on, real = asyncio.Event(), asyncio.Event(), captcha._hard_block

    async def looking(page, kind):
        there.set()
        await go_on.wait()
        return await real(page, kind)

    monkeypatch.setattr(captcha, "_hard_block", looking)
    first = asking(office, "1", stream=stream)
    await asyncio.wait_for(there.wait(), 10)
    second = asking(office, "2", stream=stream)
    await until(lambda: shared.health()["captchas"][0]["waiting"] == 1)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    go_on.set()
    await until(lambda: web(ID_A).captcha._keeper and office.alerts == [1])
    solve(office.a)
    assert said(await second) == "same answer" and sent(office) == (0, 1, 0)


@BOTH
@pytest.mark.parametrize("mode", ["now", "wait"])
@pytest.mark.parametrize("ends", ["solved", "nobody"])
async def test_a_turn_that_qwen_may_have_is_never_asked_again_elsewhere(office, mode, ends, stream):
    use(rotate=True, rotate_captcha=mode)
    parked(office.a)
    turn = asking(office, stream=stream)
    await until(lambda: web(ID_A).captcha.pending)
    if ends == "solved":
        solve(office.a)
        assert said(await turn) == "same answer"
    else:
        assert error(await turn)["code"] == "captcha_required"
    assert sent(office) == (0, 1, 0) and office.b.created == []


@BOTH
@pytest.mark.parametrize("met", [NEW, POST], ids=["new chat", "second post"])
async def test_a_stalled_message_before_the_captcha_counts_as_taken(office, met, stream):
    """The first post stalls after its first bytes; the new chat for the second, or the second itself, meets the captcha."""
    use(rotate=True, rotate_captcha="now", stall_timeout=1)
    made, asked = office.a.routes[NEW], []
    stalls = Resp(ct="text/event-stream", chunks=['data: {"response.created": {"response_id": "r"}}\n\n'], stall=True)

    def second_is_challenged(args):
        asked.append(1)
        if len(asked) == 1:
            return made(args) if met == NEW else stalls
        office.a.tab().captcha = "puzzle"
        return Resp(ct="text/html", text=CHALLENGE, chunks=[CHALLENGE])

    office.a.routes[POST] = stalls
    office.a.routes[met] = second_is_challenged
    reply = await ask(office, stream=stream)
    assert error(reply)["code"] == "captcha_required" and office.b.created == [] and len(asked) == 2


@pytest.mark.parametrize(("first", "taken"), [("nothing", False), ("a lost post", True)])
@pytest.mark.parametrize("ends", ["captcha", "html"])
async def test_the_transport_says_whether_qwen_may_have_the_turn(first, taken, ends, monkeypatch):
    monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", 0.05)
    async with FakeChrome() as chrome:
        tab = chrome.add_tab("https://chat.qwen.ai/")
        transport = fast(BrowserTransport(Settings(), port=chrome.port))
        posts = []

        def answer(args):
            posts.append(1)
            if first == "a lost post" and len(posts) == 1:
                async def reload():
                    tab.live.clear()

                return Resp(parked=True, stall=True, on_start=reload)
            if ends == "html":
                return Resp(status=405, ct="text/html", chunks=["<html>blocked</html>"])
            tab.captcha = "puzzle"
            return Resp(ct="text/html", chunks=[CHALLENGE])

        chrome.routes[POST] = answer
        with pytest.raises(CaptchaRequired if ends == "captcha" else WafBlocked) as caught:
            async for _ in transport.stream(completion_path("00000001-0000-4000-8000-000000000000"), {"messages": []}):
                pass
        assert caught.value.taken is taken and len(posts) == 1 + (first == "a lost post")
        await transport.close()


# -- a block -------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("moves", [True, False])
async def test_a_blocked_account_is_left_at_once_when_the_person_chose_that(office, moves, stream):
    use(rotate=True, rotate_on="chat_limit,block" if moves else "chat_limit")
    challenged(office.a, kind="block")
    for turn in range(2):                                                             # met, then known
        reply = await ask(office, f"{turn}", stream=stream)
        if moves:
            assert said(reply) == "same answer" and row()["moves"][0]["event"] == "block"
        else:
            assert error(reply)["code"] == "qwen_blocked" and office.b.created == []
    assert web(ID_A).captcha.blocked and len(office.a.requests(NEW)) == 1 and len(office.b.sent) == 2 * moves


# -- the breaker ---------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("mode", ["now", "wait"])
async def test_a_second_captcha_stops_such_moves_for_everybody_and_a_limit_still_moves(office, mode, stream, caplog, monkeypatch):
    use(rotate=True, rotate_captcha=mode)
    challenged(office.a)
    challenged(office.b)
    reply = await ask(office, "1", stream=stream)
    assert error(reply)["code"] == "captcha_required" and "no turn goes to another account" in error(reply)["message"], reply.text
    assert BREAKER.open and len([r for r in caplog.records if "met a captcha or a block within" in r.message]) == 1
    state = (await office.http.get("/health")).json()["rotation"]["breaker"]
    assert state["open"] and state["accounts"] == [ID_A, ID_B] and state["until"] > time.time() + 500
    solve(office.b)
    await until(lambda: not web(ID_B).captcha.pending)
    minutes(monkeypatch, 30.0)
    turn = asking(office, "2", stream=stream)                                         # home works, and still it waits
    await asyncio.sleep(0.05)
    assert not turn.done() and office.b.sent == []
    solve(office.a)
    assert said(await turn) == "same answer" and sent(office) == (0, 1, 0)
    office.a.routes[NEW] = LIMITED
    assert said(await ask(office, "3", stream=stream)) == "same answer" and sent(office) == (0, 1, 1)
    assert row()["moves"][0]["event"] == "chat_limit"
    BREAKER.until = time.time() - 1                                                   # ten minutes later
    assert not BREAKER.open


@BOTH
async def test_a_conversation_that_moved_stays_there_while_the_breaker_is_open(office, stream):
    """With no other event chosen nothing could move, and it would go back to the account with the captcha."""
    use(rotate=True, rotate_on="off", rotate_captcha="now")
    challenged(office.a)
    assert said(await ask(office, "1", stream=stream)) == "same answer" and len(office.b.sent) == 1
    BREAKER.note(ID_B)
    assert BREAKER.open
    assert said(await ask(office, "1", "same answer", "more", stream=stream)) == "same answer"
    assert sent(office) == (0, 0, 2) and row()["account"] == ID_B


@BOTH
@pytest.mark.parametrize("mode", ["now", "wait"])
async def test_a_captcha_that_was_solved_does_not_keep_the_next_account_from_handing_over(office, mode, stream, monkeypatch):
    minutes(monkeypatch, 30.0)
    use(rotate=True, rotate_captcha=mode)
    challenged(office.a)
    turn = asking(office, "1", stream=stream)
    await until(lambda: web(ID_A).captcha._keeper)
    solve(office.a)
    assert said(await turn) == "same answer"
    await until(lambda: not web(ID_A).captcha.pending)
    minutes(monkeypatch, SECONDS)
    group(office, Group("office", (ID_B, ID_A), other_projects=True))
    challenged(office.b)
    before = len(office.a.sent)
    assert said(await ask(office, "2", stream=stream)) == "same answer" and len(office.a.sent) == before + 1
    assert row()["moves"][0]["event"] == "captcha" and not BREAKER.open and BREAKER.accounts == []


def test_a_captcha_that_was_solved_does_not_count_and_a_block_does():
    one = Breaker(lambda: 0.0)
    one.note("a", "captcha"), one.solved("a"), one.note("b", "captcha")
    assert not one.open
    one.solved("b"), one.note("a"), one.note("a", "captcha"), one.solved("a"), one.solved("nobody")
    one.note("b", "captcha")
    assert one.open and one.accounts == ["a", "b"]
    one.solved("b")
    assert one.open                                                                   # ten minutes are ten minutes


@pytest.mark.parametrize("stopped", [True, False])
async def test_the_log_promises_no_moves_while_they_are_stopped(stopped, caplog):
    use(rotate=True, rotate_captcha="now")
    if stopped:
        BREAKER.note(ID_A), BREAKER.note(ID_B)

    async def leave() -> None:
        captcha.LEAVES.set(lambda posting: "now")
        with pytest.raises(CaptchaRequired):
            await captcha.wait_for_human(FakePage(["puzzle"]), timeout=0.0)

    await asyncio.create_task(leave())
    await until(lambda: "was not solved in time" in caplog.text)
    captcha.CAPTCHA.forget()
    assert ("go there at once" in caplog.text) is not stopped


def test_the_breaker_needs_two_accounts_within_ten_minutes():
    now = 0.0
    one = Breaker(lambda: now)
    one.note("a"), one.note("a")
    assert not one.open
    now = breaker.WINDOW + 1
    one.note("b")
    assert not one.open
    now += breaker.WINDOW - 1
    one.note("a")
    assert one.open and one.accounts == ["a", "b"]
    until_then = one.until
    one.note("c")
    assert one.until == until_then == now + breaker.HOLD                               # it is not lengthened
    now += breaker.HOLD
    assert not one.open and one.health() == {"open": False, "until": None, "accounts": []}


# -- projects ------------------------------------------------------------------------------------------


@BOTH
async def test_a_project_goes_along_although_the_captcha_keeps_its_account_from_being_asked(office, stream):
    use(rotate=True, rotate_captcha="now", project_header=True, projects_allowed=("work",))
    for chrome, text in ((office.a, "Speak Latin."), (office.b, "")):
        chrome.routes[f"/api/v2/projects/project-{chrome.name}"] = Resp(text=json.dumps(
            {"success": True, "data": {"id": f"project-{chrome.name}", "name": "work", "custom_instruction": text}}))
    office.b.routes["/api/v2/projects/project-b"] = lambda args: Resp(text=json.dumps(
        {"success": True, "data": {"id": "project-b", "name": "work", "custom_instruction": "", "status": True}}))
    challenged(office.a, POST)
    reply = await office.http.post(CHAT, headers={"X-Qwen-Project": "work"}, json={
        "model": "qwen4-max", "stream": stream, "messages": talk("hi")})
    assert said(reply) == "same answer" and office.b.created[0]["project_id"] == "project-b"
    assert any("Speak Latin." in str(r.get("body")) for r in office.b.requests("/api/v2/projects/project-b"))
    asked = len(office.a.requests("/api/v2/projects"))                                # nothing more into the captcha
    reply = await office.http.post(CHAT, headers={"X-Qwen-Project": "work"}, json={
        "model": "qwen4-max", "stream": stream, "messages": talk("another")})
    assert said(reply) == "same answer" and len(office.b.sent) == 2
    assert len(office.a.requests("/api/v2/projects")) == asked and web(ID_A).captcha.pending
