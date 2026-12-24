"""What several parts of rotation do together (QWEN_PROXY_ROTATE): a turn that Qwen Code cannot take and the web accounts of its
group take over, with a summary where it is too long (code_moving, moving, handoff), out of one budget of sends; an account that
is switched off meanwhile; and what callers from elsewhere are told."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from types import SimpleNamespace

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, browser_account, code_account, configure, local
from qwen_proxy import accounts, captcha, fallback, handoff, rollover
from qwen_proxy.accounts import Group, accounts_path
from qwen_proxy.captcha import block_error
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import CaptchaRequired, QuotaExhausted, TransportError, UpstreamStalled
from qwen_proxy.model_info import prompt_chars
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import dashboard, eventlog, moving
from qwen_proxy.server.code_moving import CodeMoving
from test_code_moving import IDS, asked, codes, out, runtime, says  # noqa: F401 (fixture: codes)
from test_code_moving import group as code_group
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_handoff import CAP, FACT, NEWEST, REFUSAL, SYSTEM, TASK, WORDS, past, small, text_of, world  # noqa: F401 (fixture: world)
from test_moving import BOTH, ID_C, WORK, Qwen, ask, chat_limit, error, group, row, said, talk, use, web
from test_send_log import send
from test_stall_guard import created, frame, think

LONG = [*past(7), NEWEST]


def both_out(codes, first: float = 400) -> None:  # noqa: F811
    codes.one.chat, codes.two.chat = [out(first)], [out(7000)]


def web_sends(world) -> int:  # noqa: F811
    return len(world.a.sent) + len(world.b.sent) + len(world.c.sent)


def check_summarized(qwen) -> str:
    """The one turn of ``qwen`` has the task, a summary with every fact, and the newest question; its chat's id."""
    [turn] = qwen.turns
    prompt = text_of(turn)
    assert all(prompt.count(m["content"]) == 1 for m in (SYSTEM, TASK, NEWEST)) and prompt.count(rollover.SUMMARY_LABEL) == 1
    assert {f"FACT-{word}" for word in WORDS[:7]} <= set(FACT.findall(prompt)) and "FACT-zero some words" not in prompt
    assert all(prompt_chars(text_of(p)) <= CAP for p in qwen.sent)
    return turn["chat_id"]


@BOTH
async def test_a_conversation_from_qwen_code_too_long_for_the_web_goes_on_there_with_a_summary(world, codes, stream):  # noqa: F811
    small(ID_A, "qwen4-max")
    both_out(codes)
    reply = said(await ask(world, *LONG, stream=stream))
    chat, asks = check_summarized(world.a), len(world.a.asks)
    assert asked(codes) == (1, 1, 0) and asks and web_sends(world) == asks + 1 <= fallback.MAX_SENDS and world.b.sent == []
    assert (row()["rollover"], row()["account"], row()["backend"]) == ("summary", ID_A, "web")
    # The next turn goes on in that chat, with the new message alone.
    history = [*LONG, {"role": "assistant", "content": reply}, {"role": "user", "content": "and then"}]
    reply = said(await ask(world, *history, stream=stream))
    assert world.a.sent[-1]["chat_id"] == chat and len(world.a.asks) == asks and "FACT" not in text_of(world.a.sent[-1])
    # Qwen Code is back: it has no chats, so it gets everything, and never the summary.
    for name in IDS:
        runtime(name).route.state.clear()
    codes.one.chat = [says("code")]
    history += [{"role": "assistant", "content": reply}, {"role": "user", "content": "LAST"}]
    reply = await ask(world, *history, stream=stream)
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    body = json.dumps(codes.one.chat_bodies[-1]["messages"])
    assert all(f"FACT-{word} some words" in body for word in WORDS[:7]) and rollover.SUMMARY_LABEL not in body


@BOTH
@pytest.mark.parametrize("limit", ["known", "met by the summary", "met by the turn"])
async def test_the_first_web_account_is_at_its_limit_too_and_all_of_it_is_one_budget(world, codes, limit, stream, monkeypatch):  # noqa: F811
    if limit != "met by the turn":
        small(ID_A, "qwen4-max")
    if limit == "known":
        web(ID_A).usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))
    made, real = [], fallback.SendBudget.__init__

    def counted(self, *args) -> None:
        made.append(type(self))
        real(self, *args)

    monkeypatch.setattr(fallback.SendBudget, "__init__", counted)
    both_out(codes)
    world.a.chat_out = True
    assert said(await ask(world, *LONG, stream=stream)).startswith("b-")
    check_summarized(world.b)
    assert asked(codes) == (1, 1, 0) and len(world.a.sent) == (0 if limit == "known" else 1)
    assert web_sends(world) <= fallback.MAX_SENDS and made.count(fallback.SendBudget) == 1 and len(made) == 2  # and the summaries' share
    assert [(m["from"], m["to"], m["event"]) for m in row()["moves"]][1:] == [(ID_A, ID_B, "chat_limit")]


@BOTH
@pytest.mark.parametrize("why", ["off", "refused"])
async def test_without_a_summary_nothing_too_long_goes_out_and_the_limit_is_told(world, codes, why, stream):  # noqa: F811
    small(ID_A, "qwen4-max")
    both_out(codes)
    if why == "off":
        use(code_mode="prefer", handoff="off")
    world.a.summary = REFUSAL
    reply = await ask(world, *LONG, stream=stream)
    assert (reply.status_code, error(reply)["code"]) == (429, "insufficient_quota"), reply.text
    assert 380 <= int(reply.headers["Retry-After"]) <= 401 and "one cannot take a conversation this long" in reply.text
    assert world.a.turns == world.b.sent == [] and len(world.a.asks) == (0 if why == "off" else 1)


@BOTH
@pytest.mark.parametrize("code", [(CODE_A, CODE_B), (CODE_A,)], ids=["two", "one"])
@pytest.mark.parametrize("read", ["by Qwen Code", "by nobody", "never"])
async def test_the_projects_instruction_counts_on_the_web(world, codes, code, read, stream, caplog):  # noqa: F811
    """Also for the group's only Qwen Code account, and when its limit was known before, so that nobody read the project."""
    use(code_mode="prefer", projects_allowed=("work",))
    code_group(Group("office", (ID_A, ID_B), code, other_projects=True))
    small(ID_A, "qwen4-max")
    instruction = "Speak Latin. " * 1500
    world.a.project("work", instruction=instruction)
    history = [*past(5), NEWEST]
    assert CAP - prompt_chars(instruction) < sum(prompt_chars(m["content"]) for m in history) < CAP
    both_out(codes)
    if read != "by Qwen Code":
        assert said(await ask(world, {"role": "user", "content": "hi"}, stream=stream))  # in no project: only the limits are known now
        assert not web(ID_A).projects.known()
    if read == "never":
        real = web(ID_A).projects.details

        async def fails(*args, **more):
            raise TransportError("no answer")

        web(ID_A).projects.details = fails
    caplog.set_level("INFO")
    said(await ask(world, *history, headers=WORK, stream=stream))
    turn = world.a.turns[-1]
    if read == "never":                                                             # it goes as it is: Qwen may take it
        web(ID_A).projects.details = real
        assert rollover.SUMMARY_LABEL not in text_of(turn) and "is not counted: no answer" in caplog.text
        return
    assert rollover.SUMMARY_LABEL in text_of(turn) and prompt_chars(text_of(turn)) + prompt_chars(instruction) <= CAP
    said(await ask(world, *history, stream=stream))                                 # in no project all of it fits
    assert rollover.SUMMARY_LABEL not in text_of(world.a.sent[-1])


@BOTH
async def test_with_rotation_off_the_whole_history_goes_to_the_web_as_ever(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", rotate=False)
    small(ID_A, "qwen4-max")
    both_out(codes)
    said(await ask(world, *LONG, stream=stream))
    [sent] = world.a.sent
    assert rollover.SUMMARY_LABEL not in text_of(sent) and prompt_chars(text_of(sent)) > CAP
    assert asked(codes) == (1, 0, 0) and world.b.sent == [] and "moves" not in row()


@BOTH
async def test_a_limit_here_and_a_block_there_are_one_429_with_the_time_the_block_ends(world, stream):  # noqa: F811
    world.a.chat_out = True
    web(ID_B).captcha.block(300, "300")
    for _ in range(2):                                                              # found now, then known
        reply = await ask(world, stream=stream)
        assert (reply.status_code, error(reply)["code"]) == (429, "quota_exhausted"), reply.text
        assert 0 < int(reply.headers["Retry-After"]) <= 300 and "two until" in reply.text
    assert len(world.a.sent) == 1 and world.b.sent == []


@BOTH
@pytest.mark.parametrize("other", ["limited", "free"])
async def test_a_block_here_and_a_limit_there_are_the_same_429(world, other, stream):  # noqa: F811
    web(ID_A).captcha.block(200, "200")
    if other == "limited":
        web(ID_B).usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))

    async def refuses(*args, **kwargs):
        raise block_error(web(ID_A).captcha)                                        # as BrowserTransport does
        yield

    world.a.stream = refuses
    for _ in range(2):
        reply = await ask(world, stream=stream)
        want = (429, "quota_exhausted") if other == "limited" else (503, "qwen_blocked")  # a block moves nothing
        assert (reply.status_code, error(reply)["code"]) == want, reply.text
        assert 0 < int(reply.headers["Retry-After"]) <= 200
        assert other == "free" or ("one until" in reply.text and "two until" in reply.text)
    assert world.b.sent == []


@BOTH
@pytest.mark.parametrize("code", ["off", "prefer"])
async def test_a_captcha_nobody_solved_is_told_as_one_beside_a_limit_on_the_web(world, codes, code, stream):  # noqa: F811
    use(code_mode=code)
    both_out(codes)
    web(ID_B).usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 600))

    async def refuses(*args, **kwargs):
        raise CaptchaRequired("not solved")
        yield

    world.a.stream = refuses
    reply = await ask(world, stream=stream)
    want = (503, "captcha_required") if code == "off" else (429, "insufficient_quota")
    assert (reply.status_code, error(reply)["code"]) == want and world.b.sent == [], reply.text


@BOTH
async def test_the_request_list_names_no_account_to_a_caller_from_elsewhere(world, codes, stream):  # noqa: F811
    both_out(codes)
    world.a.chat_out = True
    web(ID_B).captcha.block(200, "200")
    assert (await ask(world, stream=stream)).status_code == 429                     # its error and its reason name them all
    await ask(world, headers={"X-Qwen-Group": "nobody"})                            # before any account was chosen
    names = ("office", ID_A, ID_B, CODE_A, CODE_B, "code one", "two until", "nobody")

    async def listed(address: str) -> tuple[list[dict], str]:
        async with local(world.app, client=(address, 5)) as http:
            reply = await http.get("/ui/api/requests")
        assert reply.status_code == 200
        return reply.json()["requests"], reply.text

    here, there = await listed("127.0.0.1"), await listed("192.168.1.9")
    assert all(name in here[1] for name in ("office", ID_A, CODE_A, "code one", "nobody")) and not [n for n in names if n in there[1]]
    assert [r["error"] for r in there[0]] == [r["error"].split(":")[0] for r in here[0]] == ["unknown_group", "quota_exhausted"]
    assert [(r["id"], r["status"], r["model"], r["backend"]) for r in there[0]] == [(r["id"], r["status"], r["model"], r["backend"]) for r in here[0]]
    accounts_path().unlink()                                                        # the old rows still name them
    assert not [n for n in names[:-1] if n in (await listed("192.168.1.9"))[1]]


# -- an account that is switched off while a turn is under way -----------------------------------------------------------


def switch_off(account_id: str) -> None:
    """As the person does it, on the dashboard or in the terminal: the group stays as it is."""
    known = accounts.load()
    off = {a.id for a in (*known.browser, *known.code) if not a.enabled} | {account_id}
    configure(*(browser_account(a.id, a.label, a.port, enabled=a.id not in off) for a in known.browser),
              *(code_account(a.id, a.label, a.browser, enabled=a.id not in off) for a in known.code), groups=known.groups)


@BOTH
@pytest.mark.parametrize("known", [True, False], ids=["read before", "never read"])
async def test_a_project_is_not_read_from_an_account_that_was_switched_off(world, known, stream):  # noqa: F811
    use(rotate_captcha="wait" if known else "never", projects_allowed=("work",))    # with "wait" it is read before the turn
    world.a.project("work", instruction="Speak Latin.")
    asked, real = [], world.a.stream

    async def limited(*args, **more):
        async for _ in real(*args, **more):
            pass
        switch_off(ID_A)
        asked.append(len(world.a.calls))
        yield chat_limit()

    world.a.stream = limited
    reply = await ask(world, headers=WORK, stream=stream)
    assert len(world.a.calls) == asked[0], world.a.calls[asked[0]:]
    if known:
        assert said(reply) == "b-1" and world.b.projects["work"]["custom_instruction"] == "Speak Latin."
    else:                                                                           # nobody knows what would be left out
        assert error(reply)["code"] == "quota_exhausted" and world.b.sent == [] and world.b.projects == {}


@BOTH
@pytest.mark.parametrize("when", ["at its limit", "once it was looked at"])
async def test_an_account_that_was_switched_off_writes_no_summary(world, when, stream, monkeypatch):  # noqa: F811
    """Without that another model of it would, in the old chat (test_handoff.py)."""
    said(await ask(world, *LONG, stream=stream))
    world.a.out, before = {"qwen4-max"}, len(world.a.sent)
    if when == "at its limit":
        real = world.a.stream

        async def limited(*args, **more):
            switch_off(ID_A)
            async for chunk in real(*args, **more):
                yield chunk

        world.a.stream = limited
    else:
        signed_in = moving.signed_in

        async def later(*args):
            switch_off(ID_A)
            await signed_in(*args)

        monkeypatch.setattr(moving, "signed_in", later)
    history = [*LONG, {"role": "assistant", "content": "a-1"}, {"role": "user", "content": "and then"}]
    assert said(await ask(world, *history, stream=stream)).startswith("b-")
    assert len(world.a.sent) == before + 1 and world.a.asks == [] and world.b.asks and len(world.b.turns) == 1


@BOTH
async def test_a_summary_the_conversation_has_goes_along_although_its_account_is_off(world, stream):  # noqa: F811
    small(ID_A, "qwen4-max")
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    world.a.chat_out = True
    reply = said(await ask(world, *LONG, stream=stream))                            # it lives in "two" now, with a summary
    asks, real = len(world.b.asks), world.b.stream

    async def limited(*args, **more):
        switch_off(ID_B)
        world.b.chat_out = True
        async for chunk in real(*args, **more):
            yield chunk

    world.b.stream = limited
    history = [*LONG, {"role": "assistant", "content": reply}, {"role": "user", "content": "and then"}]
    assert said(await ask(world, *history, stream=stream)) == "c-1"
    assert len(world.b.asks) == asks and world.c.asks == [] and text_of(world.c.sent[0]).count(rollover.SUMMARY_LABEL) == 1


@BOTH
async def test_the_first_web_account_switched_off_while_qwen_code_had_the_turn_is_asked_nothing(world, codes, stream):  # noqa: F811
    use(code_mode="prefer", projects_allowed=("work",))
    codes.one.chat = [out(400)]

    async def last(request, body):
        switch_off(ID_A)
        web(ID_A).projects.clear()                                                  # else what Qwen Code read answers
        world.a.calls.clear()
        return await out(7000)(request, body)

    codes.two.chat = [last]
    reply = await ask(world, headers=WORK, stream=stream)
    assert (reply.status_code, error(reply)["code"]) == (403, "account_disabled"), reply.text
    assert world.a.calls == [] and world.b.sent == []


@pytest.mark.parametrize("known", [True, False], ids=["read before", "never read"])
async def test_qwen_code_reads_no_project_from_a_web_account_that_was_switched_off(world, codes, known, monkeypatch):  # noqa: F811
    use(code_mode="prefer", projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    if known:
        codes.one.chat = [says("first")]
        said(await ask(world, headers=WORK))
    world.a.calls.clear()
    confirm = runtime("one").confirm

    async def then_off():
        await confirm()
        switch_off(ID_A)

    monkeypatch.setattr(runtime("one"), "confirm", then_off)
    codes.one.chat = [says("second")]
    reply = await ask(world, *talk("another"), headers=WORK)
    assert reply.status_code == 200 and reply.headers["X-Qwen-Account"] == CODE_A and world.a.calls == []
    assert ("Speak Latin." in json.dumps(codes.one.chat_bodies[-1])) is known


async def test_the_check_after_a_captcha_is_about_the_account_that_writes_the_summary(monkeypatch):
    """The summary is written while the turn is on its way to another account, whose check is set."""
    seen = []

    async def mine() -> None: ...
    async def theirs() -> None: ...

    async def write(*args, **more) -> str:
        seen.append(captcha.AGAIN.get())
        return "text"

    monkeypatch.setattr(handoff, "_kept_from", lambda web, model: False)
    captcha.AGAIN.set(theirs)
    account = SimpleNamespace(id=ID_A, label="one", captcha=captcha.CaptchaState(), cache=SimpleNamespace(ask=write))
    turn = ChatRequest(model="qwen4-max", messages=[NEWEST], may_send=mine)
    leaving = SimpleNamespace(share=None, tools=None, budget=fallback.SendBudget())
    await handoff._in_the_old_chat(account, SimpleNamespace(asked=None), turn, SimpleNamespace(transport=None), "qwen3.8-max", False, True, leaving, 1, CAP)
    assert seen == [mine] and captcha.AGAIN.get() is theirs


# -- a captcha that a summary met ------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize(("mode", "by"), [("wait", "a"), ("now", "a"), ("never", None)])
async def test_who_answers_when_the_captcha_that_stopped_a_summary_was_solved_before_the_turn(world, mode, by, stream, monkeypatch):  # noqa: F811
    """``SendBudget.stopped`` still has the account. Only with a captcha that is kept until it is solved does "none is pending"
    mean that it was; without, the account is not asked again in this request."""
    use(rotate_captcha=mode)
    real = fallback.SendBudget.__init__

    def stopped(self, *args) -> None:
        real(self, *args)
        self.stopped[ID_A] = CaptchaRequired("a summary met it")

    monkeypatch.setattr(fallback.SendBudget, "__init__", stopped)
    reply = await ask(world, stream=stream)
    if by is None:
        assert error(reply)["code"] == "captcha_required" and world.a.sent == world.b.sent == []
        return
    assert said(reply) == f"{by}-1" and row()["account"] == ID_A and "moves" not in row()
    assert (len(world.a.sent), world.b.sent) == (1, [])


# -- a stream the web route began ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["least_used", "return"])
async def test_qwen_code_goes_on_in_a_stream_the_web_route_began_without_a_change_of_account(world, codes, why, monkeypatch):  # noqa: F811
    """The web route's reasoning is out, then it stalls twice: the client has a role, and ``take`` hears so."""
    if why == "return":
        codes.one.chat, codes.two.chat = [out()], [says("a1")]
        await ask(world, *talk("q1"))
        messages, stays, goes = talk("q1", "a1", "q2"), CODE_B, CODE_A
        runtime("one").route.state.clear()
    else:
        for _ in range(3):
            send(SENDS, account=CODE_A, route="code")
        messages, stays, goes = talk("q1"), CODE_A, CODE_B
    use(code_mode="fallback", rotate_order="least_used" if why == "least_used" else "list", rotate_return=why == "return")

    async def stalls():
        yield frame(created()) + frame(think("OLD"))
        raise UpstreamStalled("no output")

    seen, take = [], CodeMoving.take

    async def spied(self, web=None, *, stalled=False, continues=None):
        seen.append((stalled, continues and continues[1]))
        return await take(self, web, stalled=stalled, continues=continues)

    monkeypatch.setattr(CodeMoving, "take", spied)
    world.a.stream = Qwen.stream.__get__(world.a)                                   # replies as they are given
    world.a.replies = [stalls, stalls]
    codes.one.chat, codes.two.chat = [says("rescued")], [says("rescued")]
    before = asked(codes)
    reply = await ask(world, *messages, stream=True)
    assert seen == [(False, None), (True, True)], reply.text
    assert "OLD" in reply.text and "[switched to code/" in reply.text and "rescued" in reply.text
    assert row()["account"] == stays and sum(asked(codes)) == sum(before) + 1
    # With nothing out yet the order or the return would have chosen the other one.
    use(code_mode="prefer", rotate_order="least_used" if why == "least_used" else "list", rotate_return=why == "return")
    codes.one.chat, codes.two.chat = [says("x")], [says("x")]
    monkeypatch.setattr(CodeMoving, "take", take)
    if why == "return":
        moving.HOMES.put("office", "code", messages, stays)
    reply = await ask(world, *messages, stream=True)
    assert reply.headers["X-Qwen-Account"] == goes


# -- what others are told --------------------------------------------------------------------------------------------------


@pytest.fixture
def log_kept():
    eventlog.LOGS.clear()                                                           # it is one for the whole process
    eventlog.install()                                                              # what the server's start does
    yield
    eventlog.uninstall()


async def test_the_log_is_closed_to_callers_from_elsewhere_once_accounts_were_added(world, log_kept, monkeypatch):  # noqa: F811
    paths = ("/ui/api/logs", "/ui/api/logs/stream")
    logging.getLogger("qwen_proxy.server").warning("account one is named here")
    async with local(world.app, client=("192.168.1.9", 5)) as there, local(world.app) as here:
        for gone in (False, True):
            if gone:
                accounts_path().unlink()                                            # the old lines still name them
            for path in paths:
                reply = await there.get(path)
                assert reply.status_code == 403 and "account" not in reply.text.lower(), reply.text
        lines = (await here.get(paths[0])).json()["lines"]
        assert any("account one is named here" in line["message"] for line in lines)
        monkeypatch.setattr(accounts, "_was_there", None)                           # a process that never had any
        assert (await there.get(paths[0])).status_code == 200


async def test_a_log_stream_from_elsewhere_ends_when_the_first_account_is_added(world, log_kept):  # noqa: F811
    log, shown = logging.getLogger("qwen_proxy.server"), True
    lines = dashboard._log_events(eventlog.LOGS.last_seq, lambda: shown)
    try:
        log.warning("nobody is named")
        assert "nobody is named" in await asyncio.wait_for(anext(lines), 10)
        shown = False
        log.warning("account one is named here")
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(lines), 10)
    finally:
        with contextlib.suppress(Exception):
            await lines.aclose()
