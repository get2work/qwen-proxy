"""The account order ``least_used`` and the return to the group's first account (rotation.py, send_log.recent, the hooks in
server/moving.py), through create_app with one fake Qwen per account: test_moving.py's world. The record of sends is the real
file. What only the pure functions decide is in test_rotation.py."""

from __future__ import annotations

import time

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, code_account, configure
from code_fakes import stream_of
from qwen_proxy import rotation, send_log
from qwen_proxy.account_runtime import DEFAULT_CODE, RUNTIMES
from qwen_proxy.accounts import CODE, DEFAULT, Group
from qwen_proxy.code.backend import CodeQuotaExhausted, CodeRateLimited
from qwen_proxy.errors import ModelQuotaExhausted, QuotaExhausted
from qwen_proxy.rotation import Ask, Rules, Trouble, Turn
from qwen_proxy.send_log import SENDS, SendLog
from test_code_empty import empty_raw
from test_code_wiring import code, fake  # noqa: F401  (fixtures)
from test_integration_chat import frames, qwen_sse
from test_model_limit import captured, soon_ms
from test_moving import (  # noqa: F401  (fixtures: world, fresh is autouse)
    BOTH,
    ID_C,
    WORK,
    ask,
    fresh,
    group,
    row,
    said,
    sends,
    talk,
    use,
    web,
    world,
)
from test_send_log import Clock, send

HOUR = 3600.0


def before(account: str, count: int, model: str = "qwen4-max") -> None:
    for _ in range(count):
        send(SENDS, account=account, model=model)
    assert SENDS.flush(60)


@pytest.fixture(autouse=True)
def patient(monkeypatch):
    """A busy disk must not decide these tests; the one about a slow disk sets its own wait."""
    monkeypatch.setattr(send_log, "USE_WAIT", 30.0)


# -- least used first -----------------------------------------------------------------------------------


@BOTH
async def test_a_new_conversation_starts_on_the_least_used_account_and_stays_there(world, stream):  # noqa: F811
    use(rotate_order="least_used")
    before(ID_A, 3)
    before(ID_B, 1)
    before(ID_B, 9, "qwen3.8-max")                                                    # another model has its own limit
    world.b.replies = [qwen_sse("one", rid="b1"), qwen_sse("two", rid="b2")]
    assert said(await ask(world, *talk("1"), stream=stream)) == "one"
    assert "moves" not in row() and row()["account"] == ID_B                          # it went nowhere: it began there
    before(ID_B, 9)
    assert said(await ask(world, *talk("1", "one", "2"), stream=stream)) == "two"
    assert world.a.calls == [] and world.b.sent[1]["parent_id"] == "b1" and "moves" not in row()
    world.a.replies = [qwen_sse("new")]
    assert said(await ask(world, *talk("another"), stream=stream)) == "new"


@BOTH
@pytest.mark.parametrize("why", ["your order", "nobody sent", "not recorded", "not readable", "slow disk"])
async def test_the_groups_own_order_when_that_is_set_or_the_use_is_not_known(world, why, stream, monkeypatch):  # noqa: F811
    if why != "nobody sent":
        before(ID_A, 5)
    use(rotate_order="list" if why == "your order" else "least_used", send_log=why != "not recorded")
    if why == "not readable":
        SENDS.path.write_bytes(b"not a database " * 100)
    if why == "slow disk":
        monkeypatch.setattr(send_log, "USE_WAIT", 0.05)
        monkeypatch.setattr(SENDS, "recent", lambda *a: time.sleep(1.0) or {ID_A: 5, ID_B: 0})
    asked, real = [], SENDS.recent
    if why == "your order":
        monkeypatch.setattr(SENDS, "recent", lambda *a: asked.append(a) or real(*a))
    world.a.replies = [qwen_sse("a")]
    began = time.monotonic()
    assert said(await ask(world, stream=stream)) == "a" and world.b.calls == [] and "moves" not in row()
    assert time.monotonic() - began < 0.9 or why != "slow disk"
    assert asked == []                                                                # the record is not read for nothing


@BOTH
@pytest.mark.parametrize("why", ["no chrome", "signed out", "files"])
async def test_an_account_that_cannot_be_used_is_not_the_least_used_one(world, why, stream):  # noqa: F811
    """One nobody ever signed in to has no sends at all."""
    use(rotate_order="least_used")
    before(ID_A, 5)
    headers = None
    if why == "no chrome":
        world.b.up = False
    elif why == "signed out":
        async def nobody(token=None, **_):
            return False

        world.b.logged_in = nobody
    else:
        world.a.project("work", files=1)
        world.b.project("work")
        headers = WORK
    world.a.replies = [qwen_sse("a")]
    assert said(await ask(world, stream=stream, headers=headers)) == "a"
    assert world.b.sent == [] and "moves" not in row() and row()["account"] == ID_A


@BOTH
async def test_a_limit_on_the_least_used_account_moves_the_turn_on(world, stream):  # noqa: F811
    use(rotate_order="least_used")
    before(ID_A, 5)
    world.b.replies, world.a.replies = [captured(soon_ms())], [qwen_sse("a"), qwen_sse("a again")]
    assert said(await ask(world, stream=stream)) == "a"
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"]) == (ID_B, ID_A, "model_limit")
    assert said(await ask(world, *talk("other"), stream=stream)) == "a again" and len(world.b.sent) == 1
    assert "moves" not in row()                                                       # it began on the only one that works


# -- back to the first account ------------------------------------------------------------------------------


async def moved(world, stream, **settings) -> None:  # noqa: F811
    """A conversation that went from the first account to the second at the model's limit."""
    use(rotate_return=True, **settings)
    world.a.replies = [qwen_sse("one", rid="a1"), captured(soon_ms())]
    world.b.replies = [qwen_sse("two", rid="b1"), qwen_sse("on b", rid="b2")]
    assert said(await ask(world, *talk("1"), stream=stream)) == "one"
    assert said(await ask(world, *talk("1", "one", "2"), stream=stream)) == "two"
    assert row()["account"] == ID_B
    world.a.replies = [qwen_sse("on a", rid="a2"), qwen_sse("still a", rid="a3")]


THEN = talk("1", "one", "2", "two", "3")


@BOTH
async def test_a_conversation_goes_back_once_the_limit_is_over_and_stays(world, stream):  # noqa: F811
    await moved(world, stream)
    web(ID_A).usage.model_limits["qwen4-max"]["recovers_at"] = time.time() - 1
    assert said(await ask(world, *THEN, stream=stream)) == "on a"
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"]) == (ID_B, ID_A, "return")
    assert "two" in world.a.prompts()[-1] and "one" in world.a.prompts()[-1]            # the whole history
    assert said(await ask(world, *THEN, *talk("4", "on a", "5")[1:], stream=stream)) == "still a"
    assert "moves" not in row() and len(world.b.sent) == 1


@BOTH
@pytest.mark.parametrize("why", ["off", "limited", "a probe is due", "no time", "chat limit", "tool result", "least used"])
async def test_it_stays_while_that_account_does_not_surely_work_or_the_turn_goes_on(world, why, stream):  # noqa: F811
    await moved(world, stream, **({"rotate_order": "least_used"} if why == "least used" else {}))
    usage, then = web(ID_A).usage, THEN
    if why == "a probe is due":                                                       # another turn may find out, not this one
        usage.model_limits["qwen4-max"]["next_probe"] = 0
    elif why == "no time":
        usage.model_limits["qwen4-max"] |= {"recovers_at": None, "next_probe": 0}
    elif why != "limited":
        usage.clear()
    if why == "off":
        use()
    elif why == "chat limit":
        usage.note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + HOUR))
        usage.chat_limited["next_probe"] = 0
    elif why == "tool result":
        call = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
        then = [*talk("1", "one", "2"), {"role": "assistant", "content": "two", "tool_calls": [call]},
                {"role": "tool", "tool_call_id": "c1", "content": "42"}]
    count = len(world.a.sent)
    assert said(await ask(world, *then, stream=stream)) == "on b"
    assert len(world.a.sent) == count and "moves" not in row()


@BOTH
async def test_a_return_that_meets_the_limit_again_goes_on_where_it_was(world, stream):  # noqa: F811
    await moved(world, stream)
    web(ID_A).usage.clear()
    world.a.replies = [captured(soon_ms())]
    assert said(await ask(world, *THEN, stream=stream)) == "on b"
    assert [(m["from"], m["to"], m["event"]) for m in row()["moves"]] == [(ID_B, ID_A, "return"), (ID_A, ID_B, "model_limit")]
    assert sends("account, kind")[-2:] == [(ID_A, "turn"), (ID_B, "move")]


# -- in a stream that Qwen Code began --------------------------------------------------------------------------


def begun_by_qwen_code(world, fake, **settings) -> None:  # noqa: F811
    """The default Qwen Code account sends the role and then nothing, twice; the web route goes on in its stream."""
    group(world, Group("office", (ID_A, ID_B), code=(DEFAULT,), other_projects=True))
    use(code_mode="prefer", **settings)
    fake.chat = [stream_of(empty_raw("nothing at all")), stream_of(empty_raw("nothing at all"))]


def went_on(reply) -> str:
    """The text the web route gave in Qwen Code's stream: the one role in it is the gateway's (``data:`` without a space, which
    ``said`` does not read)."""
    assert reply.status_code == 200 and reply.text.startswith("data:{"), reply.text
    chunks = frames(reply.text.replace("data:{", "data: {"))
    assert chunks[-1] == "[DONE]" and not any("error" in c for c in chunks[:-1]), reply.text
    assert [n for n, c in enumerate(chunks[:-1]) if c.get("choices") and "role" in c["choices"][0]["delta"]] == [0], reply.text
    return "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks[:-1] if c.get("choices"))


@pytest.mark.parametrize("up", [True, False], ids=["it runs", "its Chrome is off"])
async def test_the_order_does_not_choose_the_account_once_part_of_the_reply_is_out(world, fake, code, up):  # noqa: F811
    before(ID_A, 5)
    begun_by_qwen_code(world, fake, rotate_order="least_used")
    world.b.up = up
    world.a.replies, world.b.replies = [qwen_sse("a")], [qwen_sse("b")]
    assert went_on(await ask(world, stream=True)) == "a" and world.b.sent == [] and "moves" not in row()
    assert len(fake.chat_bodies) == 2                                                       # Qwen Code did begin the stream


@pytest.mark.parametrize("up", [True, False], ids=["it runs", "the first Chrome is off"])
async def test_a_conversation_does_not_return_once_part_of_the_reply_is_out(world, fake, code, up):  # noqa: F811
    await moved(world, True)
    web(ID_A).usage.clear()
    begun_by_qwen_code(world, fake, rotate_return=True)
    world.a.up, count = up, len(world.a.sent)
    assert went_on(await ask(world, *THEN, stream=True)) == "on b" and len(world.a.sent) == count and "moves" not in row()
    assert len(fake.chat_bodies) == 2


# -- what the record says ---------------------------------------------------------------------------------


def limit(clock: Clock, hours: float | None = 2.0) -> ModelQuotaExhausted:
    return ModelQuotaExhausted("x", recovers_at=None if hours is None else clock.now + hours * HOUR)


def test_the_use_of_a_day_or_since_the_last_limit(tmp_path):
    clock = Clock()
    record = SendLog(tmp_path / "sends.db", clock=clock)

    def used(*ids: str) -> dict:
        return record.recent(ids or (ID_A, ID_B, ID_C), "web", "qwen4-max-thinking@app")

    assert used() == {ID_A: 0, ID_B: 0, ID_C: 0}                                        # no file yet
    for _ in range(2):
        send(record, account=ID_A)
    clock.now += 25 * HOUR
    for account, count in ((ID_A, 3), (ID_B, 4)):
        for _ in range(count):
            send(record, account=account)
    send(record, account=ID_A, model="qwen3.8-max")
    send(record, account=ID_A, route="code")
    assert used() == {ID_A: 3, ID_B: 4, ID_C: 0}
    clock.now += 1
    send(record, limit(clock), account=ID_B)
    assert used(ID_B) == {ID_B: 4}                                                      # it still holds, and refused is not used
    clock.now += 3 * HOUR
    assert used(ID_B) == {ID_B: 0}                                                      # over: the count began again
    send(record, account=ID_B)
    assert used(ID_A, ID_B) == {ID_A: 3, ID_B: 1}


# -- Qwen Code accounts ---------------------------------------------------------------------------------------
# Its loop is not in this tree: these are the functions as that loop calls them, over the real state of the accounts.


NEW = talk("hi")
EXPLICIT = Ask("qwen4-max", automatic=False)                                            # so the reserve is no matter


@pytest.fixture
def coders() -> tuple[rotation.Member, ...]:
    group = Group("office", (), (CODE_B, CODE_A, DEFAULT))
    known = configure(code_account(CODE_A, "one"), code_account(CODE_B, "two"), groups=(group,))
    found = rotation.members(known, group, CODE, lambda c: DEFAULT_CODE if c is None else RUNTIMES._code_of(c, known))
    for member in found[:2]:
        member.runtime.route.auth.load = lambda **_: object()                           # logged in; the default is not
    return found


async def test_the_least_used_qwen_code_account_comes_first_by_all_its_models(coders, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(SENDS, "clock", clock)
    monkeypatch.setattr(SENDS, "_next_prune", {})
    two, one, default = coders
    rules, ids = Rules(True, order="least_used"), [m.id for m in coders]
    for account, model, count in ((CODE_B, "qwen3.8-max", 3), (CODE_A, "qwen4-max", 2), (CODE_A, "qwen4-max", 0)):
        for _ in range(count):
            send(SENDS, account=account, route="code", model=model)
    send(SENDS, account=CODE_A, route="web")
    clock.now += 6 * 24 * HOUR                                                          # a weekly limit
    sent = await send_log.recent_sends(ids, "code", "qwen4-max")
    assert sent == {CODE_B: 3, CODE_A: 2, DEFAULT: 0}
    turn = Turn("office", rotation.ordered(coders, rules), EXPLICIT, rules)
    turn.by_use(sent)
    assert turn.next() is one and turn.own is two and turn.why_left(turn.own) is None    # the default is not logged in
    assert turn.may_leave(CodeQuotaExhausted("x", reset_at=clock.now + HOUR)) and turn.next() is two
    assert turn.why_left(one) == "code_quota"
    send(SENDS, CodeQuotaExhausted("x", reset_at=clock.now + HOUR), account=CODE_B, route="code")
    clock.now += 2 * HOUR
    assert (await send_log.recent_sends(ids, "code", "qwen4-max"))[CODE_B] == 0
    clock.now += 2 * 24 * HOUR
    assert (await send_log.recent_sends(ids, "code", "qwen4-max"))[CODE_A] == 0


@pytest.mark.parametrize("why", ["quota", "rate", "signed out", "tool result", "least used", "off"])
def test_a_qwen_code_conversation_goes_back_when_its_first_account_works_again(coders, why):
    two, one, _ = coders
    state, messages, home = two.runtime.route.state, NEW, one.id
    rules = Rules(True, go_back=why != "off", order="least_used" if why == "least used" else "list")

    def order() -> list[rotation.Member]:
        return rotation.ordered(coders, rotation.returning(rules, coders, EXPLICIT, messages), home)[:2]

    if why == "quota":
        state.note_failure(CodeQuotaExhausted("x", reset_at=time.time() + HOUR))
    elif why == "rate":
        state.note_failure(CodeRateLimited("x", retry_after=60))
    elif why == "signed out":
        two.runtime.route.auth.load = lambda **_: None
    elif why == "tool result":
        messages = [*NEW, {"role": "tool", "content": "42"}]
    assert order()[0] is one
    state.exhausted_until = state.cooldown_until = None
    two.runtime.route.auth.load = lambda **_: object()
    messages, rules = NEW, Rules(True, go_back=True)
    assert order() == [two, one]
    turn = Turn("office", order(), EXPLICIT, rules, home=home)
    assert turn.next() is two and turn.own is one and turn.why_left(one) == "return"


def test_the_loops_own_look_decides_whether_an_account_works(coders):
    """The weekly % of an account no turn went to for half an hour is not known: the Qwen Code loop reads it again."""
    rules, looked = Rules(True, go_back=True), []

    def look(member, ask):
        looked.append(member.id)
        return answer

    answer = None
    assert not rotation.returning(rules, coders, Ask("qwen4-max"), NEW).go_back           # why_not: at its reserve, as far as known
    assert rotation.returning(rules, coders, Ask("qwen4-max"), NEW, look).go_back and looked == [CODE_B]
    answer = Trouble("wrong_login", CodeQuotaExhausted("x"))
    assert not rotation.returning(rules, coders, EXPLICIT, NEW, look).go_back
