"""What several parts of rotation do together (QWEN_PROXY_ROTATE): a turn that Qwen Code cannot take and the web accounts of its
group take over, with a summary where it is too long (code_moving, moving, handoff), out of one budget of sends."""

from __future__ import annotations

import json
import time

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, local
from qwen_proxy import fallback, rollover
from qwen_proxy.accounts import Group, accounts_path
from qwen_proxy.captcha import block_error
from qwen_proxy.errors import CaptchaRequired, QuotaExhausted, TransportError
from qwen_proxy.model_info import prompt_chars
from test_code_moving import IDS, asked, codes, out, runtime, says  # noqa: F401 (fixture: codes)
from test_code_moving import group as code_group
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_handoff import CAP, FACT, NEWEST, REFUSAL, SYSTEM, TASK, WORDS, past, small, text_of, world  # noqa: F401 (fixture: world)
from test_moving import BOTH, WORK, ask, error, row, said, use, web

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
