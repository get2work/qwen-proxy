"""rotation.py: which account of a group takes a turn. Pure logic: no request is sent (test_moving.py has those). The accounts' state is the real one (account_runtime) where `why_not` reads it, a table where only the order matters."""

from __future__ import annotations

import random
import time

import pytest

from account_fakes import CODE_A, ID_A, ID_B, browser_account, code_account, configure
from qwen_proxy import accounts, rotation
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import BROWSER, CODE, DEFAULT, Group
from qwen_proxy.code.backend import CodeQuotaExhausted, CodeRateLimited
from qwen_proxy.errors import (
    AccountDisabled,
    AccountNotSignedIn,
    CaptchaRequired,
    ConversationTooLong,
    ModelQuotaExhausted,
    ModelUnavailable,
    ProjectError,
    QuotaExhausted,
    QwenBlocked,
    QwenError,
    RateLimited,
    TransportError,
    UploadQuotaExhausted,
    UpstreamRejected,
    WafBlocked,
)
from qwen_proxy.rotation import Ask, Homes, Member, Rules, Trouble, Turn, event_of, first, members, ordered, why_not
from qwen_proxy.server.errors import error_response
from qwen_proxy.settings import Settings, load_settings
from qwen_proxy.usage import MODEL_PROBE_SECONDS

ON = Rules(on=True)
ALL = Rules(on=True, events=frozenset(rotation.EVENTS), captcha="now")
ASK = Ask("qwen4-max")
A, B, C = (Member(f"browser-{x * 12}", x) for x in "abc")


def quota(back: float | None = None) -> QuotaExhausted:
    return QuotaExhausted("the chat limit is reached", recovers_at=back)


def model_limit(back: float | None = None) -> ModelQuotaExhausted:
    return ModelQuotaExhausted("the limit for Qwen4-Max", model="qwen4-max", recovers_at=back, said="so")


def turn(*queue: Member, known: dict[Member, Trouble] | None = None, rules: Rules = ON, ask: Ask = ASK,
         home: str | None = None) -> Turn:
    return Turn("g", queue, ask, rules, home=home, look=lambda m, _: (known or {}).get(m))


# -- rules -----------------------------------------------------------------------------------------------


def test_the_settings_are_the_rules():
    assert rotation.current_rules(Settings()) == Rules()
    assert Rules().on is False and Rules().captcha == "never" and Rules().reserve is True
    assert Rules().events == {"chat_limit", "model_limit", "upload_limit", "code_quota"}  # a block is a risk for the next one
    assert rotation.parse_events("chat_limit,block") == {"chat_limit", "block"} and rotation.CAPTCHA_MODES == ("never", "wait", "now")
    assert not ON.leaves("captcha") and not ON.leaves("block")
    settings = load_settings(environ={"QWEN_PROXY_ROTATE": "1", "QWEN_PROXY_ROTATE_ON": "chat_limit, code_rate",
                                      "QWEN_PROXY_ROTATE_CAPTCHA": "Wait", "QWEN_PROXY_ROTATE_ORDER": "least_used",
                                      "QWEN_PROXY_ROTATE_RETURN": "1", "QWEN_PROXY_ROTATE_RESERVE": "0"})
    assert rotation.current_rules(settings) == Rules(True, frozenset({"chat_limit", "code_rate"}), "least_used", True, False, "wait")
    assert rotation.parse_events("off") == rotation.parse_events("") == frozenset()
    with pytest.raises(ValueError, match="unknown 'captcha'"):
        rotation.parse_events("chat_limit,captcha")


def test_a_bad_value_means_the_default(caplog):
    settings = load_settings(environ={"QWEN_PROXY_ROTATE_ON": "everything", "QWEN_PROXY_ROTATE_CAPTCHA": "maybe"})
    assert rotation.current_rules(settings) == Rules() and "QWEN_PROXY_ROTATE_ON" in caplog.text


@pytest.mark.parametrize(("exc", "kind", "event"), [
    (quota(), BROWSER, "chat_limit"), (model_limit(), BROWSER, "model_limit"),
    (UploadQuotaExhausted("x"), BROWSER, "upload_limit"), (QwenBlocked("x", retry_after=5), BROWSER, "block"),
    (CaptchaRequired("x"), BROWSER, "captcha"), (WafBlocked("x"), BROWSER, "captcha"),
    (RateLimited("x"), BROWSER, None), (UpstreamRejected("x"), BROWSER, None), (TransportError("x"), BROWSER, None),
    (CodeQuotaExhausted("x"), CODE, "code_quota"), (CodeRateLimited("x"), CODE, "code_rate"), (TransportError("x"), CODE, None)])
def test_which_error_is_which_event(exc, kind, event):
    assert event_of(exc, kind) == event


def test_the_web_chat_of_the_group_comes_before_qwen_code_in_fallback_mode():
    assert rotation.routes("fallback") == (BROWSER, CODE) and rotation.routes("prefer") == (CODE, BROWSER)
    assert rotation.routes("off") == rotation.routes("explicit") == (BROWSER,)
    assert {rotation.routes(m, explicit=True) for m in ("off", "prefer", "fallback")} == {(CODE,)}


# -- members ---------------------------------------------------------------------------------------------


def test_members_are_the_groups_own_in_its_order():
    group = Group("g", (ID_B, DEFAULT), (CODE_A,))
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "home", 9224, enabled=False),
                      code_account(CODE_A, "code"), groups=(group,))
    found = members(known, group, BROWSER)
    assert [(m.id, m.label, m.enabled) for m in found] == [(ID_B, "home", False), (DEFAULT, "default", True)]
    assert first(found).id == DEFAULT and first(found[:1]) is None and first(()) is None
    assert [m.label for m in members(known, group, CODE)] == ["code"]


@pytest.fixture
def work() -> Member:
    known = configure(browser_account(ID_A, "work", 9223), groups=(Group("g", (ID_A,)),))
    return members(known, known.groups[0], BROWSER, RUNTIMES.web)[0]


def test_why_not_says_what_is_known_and_when_it_is_over(work):
    back, usage = time.time() + 7200, work.runtime.usage
    assert why_not(work, ASK) is None
    usage.note_upload_limit(UploadQuotaExhausted("up", recovers_at=back, said="so"))
    assert why_not(work, ASK) is None                                    # the turn has no file
    assert why_not(work, Ask("qwen4-max", new_file=True)).event == "upload_limit"
    usage.note_model_limit(model_limit(back))
    assert why_not(work, Ask("qwen3.8-max")) is None
    for _ in range(3):
        trouble = why_not(work, ASK)
        assert (trouble.event, trouble.back_at) == ("model_limit", back)
    usage.note_chat_limit(quota())
    assert (trouble := why_not(work, Ask("qwen3.8-max"))).event == "chat_limit"
    assert trouble.back_at == pytest.approx(time.time() + MODEL_PROBE_SECONDS, abs=5)
    assert (trouble := why_not(work, ASK)).event == "chat_limit" and trouble.back_at == back  # both must be over
    usage._wall = lambda: time.time() + MODEL_PROBE_SECONDS + 1          # a turn sent now would find out
    assert why_not(work, ASK) is None and usage.model_limit("qwen4-max") is None  # and its probe was not used up


def test_why_not_knows_captchas_blocks_models_and_disabled_accounts(work):
    from dataclasses import replace

    state = work.runtime.captcha
    state.begin()
    assert (why_not(work, ASK).event, why_not(work, ASK).back_at) == ("captcha", None)
    state.end("solved")
    state.block(300, "300")
    trouble = why_not(work, ASK)
    assert trouble.event == "block" and trouble.back_at == pytest.approx(time.time() + 300, abs=5)
    state.unblock()
    work.runtime.live.remember({"data": [{"id": "qwen3.8-max", "info": {}}]})
    assert why_not(work, ASK).event == "no_model" and why_not(work, Ask("qwen3.8-max")) is None
    off = why_not(replace(work, enabled=False), ASK)
    assert off.event == "disabled" and isinstance(off.error, AccountDisabled)


def test_why_not_for_qwen_code():
    known = configure(browser_account(ID_A, "work", 9223), code_account(CODE_A, "code", ID_A), groups=(Group("g", (), (CODE_A,)),))
    runtime = RUNTIMES.choose("code").code
    [code] = members(known, known.groups[0], CODE, lambda _: runtime)
    assert why_not(code, ASK).event == "signed_out"
    runtime.route.auth.load = lambda **_: object()
    assert why_not(code, ASK).event == "code_reserve"                     # its weekly % is not known
    assert why_not(code, Ask("qwen4-max", automatic=False)) is None       # a code/ id may use the reserve
    now = time.time()
    runtime.route.state.cooldown_until = now + 60
    assert (why_not(code, ASK).event, why_not(code, ASK).back_at) == ("code_rate", now + 60)
    runtime.route.state.exhausted_until = now + 3600
    assert (why_not(code, ASK).event, why_not(code, ASK).back_at) == ("code_quota", now + 3600)


# -- order -----------------------------------------------------------------------------------------------


def test_the_order_is_home_then_the_groups_own_or_the_least_used():
    least = Rules(on=True, order="least_used")
    assert ordered((A, B, C), ON) == [A, B, C]
    assert ordered((A, B, C), ON, B.id) == [B, A, C]
    assert ordered((A, B, C), ON, "browser-elsewhere") == [A, B, C]       # a home outside the group is none
    assert ordered((A, B, C), least, sends={A.id: 5, B.id: 2}) == [C, B, A]
    assert ordered((A, B, C), least, A.id, {A.id: 5, B.id: 2}) == [A, C, B]
    assert ordered((A, B, C), least) == [A, B, C]                         # nobody knows how much was sent
    assert ordered((A, B, C), Rules(on=True, go_back=True), C.id) == [A, C, B]


def test_the_least_used_account_is_tried_first_and_the_turn_still_belongs_to_the_first():
    one = turn(A, B, C, rules=Rules(on=True, order="least_used"), known={C: Trouble("not_running", TransportError("x"))})
    one.by_use({A.id: 5, B.id: 2})                                        # C was never used: it never worked
    assert one.next() is B and one.own is A and one.home is None
    unknown = turn(A, B, rules=Rules(on=True, order="least_used"))
    unknown.by_use(None)
    assert unknown.next() is A
    settled = turn(B, A, C, rules=Rules(on=True, order="least_used"), home=B.id)
    settled.by_use({B.id: 9})
    assert settled.next() is settled.own is B and settled.home == B.id
    assert turn(A, home="browser-elsewhere").home is None


def test_with_the_rules_off_neither_the_order_nor_the_return_changes_the_account(work):
    """Part of the reply is out (app.web_turn, role_sent)."""
    new = [{"role": "user", "content": "hi"}]
    for rules in (Rules(on=False, go_back=True), Rules(on=False, order="least_used"), Rules(on=False, order="least_used", go_back=True)):
        assert rotation.returning(rules, (work, B), ASK, new) == Rules(on=False)


def test_a_conversation_may_return_only_when_no_limit_is_known_any_more(work):
    back, new, usage = Rules(on=True, go_back=True), [{"role": "user", "content": "hi"}], work.runtime.usage

    def may(ask: Ask = ASK, messages=new, rules: Rules = back) -> bool:
        return rotation.returning(rules, (work, B), ask, messages).go_back

    assert may() and not may(rules=ON) and not may(rules=Rules(on=True, go_back=True, order="least_used"))
    assert not may(messages=[*new, {"role": "tool", "content": "42"}]) and not may(messages=[])
    usage.note_upload_limit(UploadQuotaExhausted("up", recovers_at=time.time() + 60, said="so"))
    usage.upload["next_probe"] = 0
    assert may() and not may(Ask("qwen4-max", new_file=True))
    usage.note_model_limit(model_limit())
    usage.model_limits["qwen4-max"]["next_probe"] = 0
    assert why_not(work, ASK) is None and not may() and may(Ask("qwen3.8-max"))  # another turn may find out, not this one


# -- one turn --------------------------------------------------------------------------------------------


def test_a_limit_moves_the_turn_and_a_known_one_costs_no_try():
    one = turn(A, B, C, known={B: Trouble("chat_limit", quota(), 5.0)})
    assert one.next() is A and one.may_leave(quota(9.0)) and one.next() is C
    one.landed()
    assert not one.may_leave(quota(9.0))
    with pytest.raises(RuntimeError):
        one.next()


def test_no_account_is_handed_out_before_the_last_one_was_left():
    one = turn(A, B)
    one.next()
    with pytest.raises(RuntimeError):
        one.next()                                                        # nobody said how A ended
    assert not one.may_leave(UpstreamRejected("x"))
    with pytest.raises(RuntimeError):
        one.next()                                                        # and this is no reason to leave it


@pytest.mark.parametrize(("exc", "rules"), [
    (quota(), Rules()), (quota(), Rules(on=True, events=frozenset({"block"}))), (CaptchaRequired("x"), Rules(on=True, captcha="never")),
    (RateLimited("x"), ON), (UpstreamRejected("x"), ON), (AccountNotSignedIn("x"), ON), (TransportError("x"), ON)])
def test_what_does_not_move_a_turn(exc, rules):
    one = turn(A, B, rules=rules)
    assert one.next() is A and not one.may_leave(exc, sent=False) and one.final(exc) is exc
    known = turn(A, B, rules=rules, known={A: Trouble(event_of(exc) or "signed_out", exc)})
    assert known.next() is A                                              # it ends there as it does today


@pytest.mark.parametrize(("mode", "known", "met"), [("now", B, True), ("wait", A, True), ("never", A, False)])
def test_the_three_ways_with_a_captcha(mode, known, met):
    rules = Rules(on=True, captcha=mode)
    waiting = turn(A, B, rules=rules, known={A: Trouble("captcha", CaptchaRequired("x"))})
    assert waiting.next() is known                                        # `wait` waits at the turn's own account first
    fresh = turn(A, B, rules=rules)
    assert fresh.next() is A and fresh.may_leave(CaptchaRequired("nobody came")) is met


def test_the_reserve_moves_only_when_it_counts():
    trouble = {A: Trouble("code_reserve", quota())}
    assert turn(A, B, known=trouble).next() is B
    assert turn(A, B, known=trouble, rules=Rules(on=True, reserve=False)).next() is A


@pytest.mark.parametrize("exc", [AccountNotSignedIn("x"), ProjectError("x"), ModelUnavailable("x"), TransportError("x")])
def test_an_account_moved_to_that_cannot_be_used_is_passed_over_and_the_first_limit_is_told(exc):
    one = turn(A, B)
    one.next(), one.may_leave(quota(time.time() + 600))
    assert one.next() is B and one.may_leave(exc, sent=False)
    with pytest.raises(QuotaExhausted, match="B? ?failed"):
        one.next()
    sent = turn(A, B)
    sent.next(), sent.may_leave(quota(time.time() + 600)), sent.next()
    lost = TransportError("x")
    assert not sent.may_leave(lost) and sent.final(lost) is lost          # Qwen may have taken it: no third account


def test_an_account_that_was_never_asked_is_not_what_the_client_hears_of_when_the_sends_are_used_up():
    one = turn(A, B)
    one.next(), one.may_leave(quota(time.time() + 600)), one.next()
    lost = TransportError("x")
    assert one.may_leave(lost, sent=False) and isinstance(one.final(lost), QuotaExhausted)


def test_a_conversation_that_is_too_long_there_says_so():
    one = turn(A, B)
    one.next(), one.may_leave(quota(time.time() + 600)), one.next()
    assert one.may_leave(ConversationTooLong("x"), sent=False)
    with pytest.raises(QuotaExhausted, match="b cannot take a conversation this long"):
        one.next()


def test_one_account_alone_ends_as_without_a_group():
    limit = quota(5.0)
    one = turn(A, known={A: Trouble("chat_limit", limit, 5.0)})
    assert one.next() is A and not one.may_leave(limit) and one.final(limit) is limit
    from dataclasses import replace

    off = replace(B, enabled=False)
    assert turn(A, off, known={A: Trouble("chat_limit", limit, 5.0), off: Trouble("disabled", AccountDisabled("x"))}).next() is A


def test_the_backup_model_answers_only_after_every_account_was_asked_for_the_model():
    known = {A: Trouble("model_limit", model_limit(9.0), 9.0), B: Trouble("model_limit", model_limit(5.0), 5.0)}
    ask = Ask("qwen4-max", backup=True)
    one = turn(A, B, C, known=known, ask=ask)
    assert one.next() is C and not one.backup and one.holds(model_limit())  # not on C: the conversation is on A
    assert one.may_leave(model_limit(7.0)) and one.next() is A and one.backup and not one.holds(model_limit())
    with pytest.raises(ModelQuotaExhausted):
        turn(A, B, known=known).next()                                    # no backup is configured
    off = turn(A, B, ask=ask, rules=Rules(on=True, events=frozenset()))
    assert off.next() is A and not off.holds(model_limit())               # a model's limit is for the backup models alone


def test_the_backup_model_may_answer_on_the_account_that_was_asked_first():
    """Without a group it would: the same account, but another model."""
    one = turn(A, B, ask=Ask("qwen4-max", backup=True))
    assert one.next() is A and one.holds(model_limit()) and not one.holds(ModelUnavailable("x"))
    assert one.may_leave(model_limit(900.0)) and one.next() is B and one.holds(model_limit())
    assert one.may_leave(model_limit(600.0)) and one.next() is A and one.backup
    assert one.may_leave(ModelQuotaExhausted("x", model="qwen3.8-max", recovers_at=700.0))
    with pytest.raises(ModelQuotaExhausted) as caught:
        one.next()                                                        # once
    assert caught.value.usable_at == 600.0


def test_the_backup_model_answers_where_the_conversation_is_and_right_there_when_it_can():
    ask, known = Ask("qwen4-max", backup=True), {A: Trouble("model_limit", model_limit(9.0), 9.0)}
    back = turn(A, B, known=known, ask=ask, home=B.id)                    # QWEN_PROXY_ROTATE_RETURN: A is only tried first
    assert back.next() is B and not back.holds(model_limit()) and back.backup  # nobody is left to take it
    assert back.may_leave(model_limit(5.0))
    with pytest.raises(ModelQuotaExhausted):
        back.next()                                                       # that was the attempt
    for trouble in (Trouble("chat_limit", quota(9.0), 9.0), Trouble("captcha", CaptchaRequired("x"))):
        with pytest.raises(QwenError):                                    # A can answer with no model at all
            turn(A, B, known={A: trouble, B: known[A]}, ask=ask, rules=ALL).next()


def test_a_failed_backup_model_leaves_what_is_known_of_the_model_asked_for():
    known = {A: Trouble("model_limit", model_limit(600.0), 600.0), B: Trouble("chat_limit", quota(7200.0), 7200.0)}
    one = turn(A, B, known=known, ask=Ask("qwen4-max", backup=True))
    assert one.next() is A and one.backup
    rejected = UpstreamRejected("no")
    assert not one.may_leave(rejected) and one.final(rejected) is rejected  # it happened to the turn itself
    assert one.final(model_limit(600.0)).usable_at == 600.0
    limited = turn(A, B, known=known, ask=Ask("qwen4-max", backup=True))
    limited.next(), limited.may_leave(quota(9000.0))                      # the whole account now
    assert limited.troubles[A].back_at == 9000.0 and limited.final(quota(9000.0)).usable_at == 7200.0


def test_the_verdict_takes_the_troubles_of_both_lists_of_a_group():
    code = Member("code-aaaaaaaaaaaa", "code", CODE)
    both = {code: Trouble("code_quota", CodeQuotaExhausted("q", reset_at=50.0), 50.0), A: Trouble("chat_limit", quota(9.0), 9.0)}
    said = rotation.verdict("g", both, A)
    assert said.usable_at == 9.0 and "code until" in said.message and "a until" in said.message


def test_the_verdict_is_the_error_of_the_account_that_is_back_first():
    now = time.time()
    one = turn(A, B, C, known={B: Trouble("model_limit", model_limit(now + 300), now + 300)}, rules=ALL)
    one.next(), one.may_leave(quota(now + 7200)), one.next()
    assert one.may_leave(QwenBlocked("blocked", retry_after=900, retry_at=now + 900))
    with pytest.raises(ModelQuotaExhausted) as caught:
        one.next()
    answer = error_response(caught.value)
    assert answer.status_code == 429 and 298 <= int(answer.headers["Retry-After"]) <= 300
    assert all(f"{m.label} until " in caught.value.message for m in (A, B, C))
    assert model_limit().usable_at is None                                # the class itself is untouched


def test_a_block_that_ends_first_is_told_as_the_limit_of_another_account():
    now = time.time()
    block = Trouble("block", QwenBlocked("blocked", retry_after=300, retry_at=now + 300), now + 300)
    limits = {A: Trouble("chat_limit", quota(now + 7200), now + 7200), B: block, C: Trouble("model_limit", model_limit(now + 3600), now + 3600)}
    answer = error_response(rotation.verdict("g", limits, A))
    assert answer.status_code == 429 and b"model_quota_exhausted" in answer.body and 298 <= int(answer.headers["Retry-After"]) <= 300
    for others in ({}, {A: Trouble("captcha", CaptchaRequired("x"))}, {A: Trouble("disabled", QwenError("off"))}):
        blocked = error_response(rotation.verdict("g", {**others, B: block}, A))
        assert blocked.status_code == 503 and b"qwen_blocked" in blocked.body


def test_a_block_on_the_turns_own_account_is_told_as_the_limit_when_nobody_else_can_take_it():
    now = time.time()
    block = QwenBlocked("blocked", retry_after=200, retry_at=now + 200)
    limited = Trouble("chat_limit", quota(now + 600), now + 600)

    def told(known, *members):
        one = turn(*members, known=known)                                 # the default events: a block moves nothing
        assert one.next() is A and not one.may_leave(block)
        return one.final(block)

    for known in ({B: limited}, {A: Trouble("block", block, now + 200), B: limited}):
        answer = error_response(told(known, A, B))
        assert answer.status_code == 429 and b"quota_exhausted" in answer.body and 198 <= int(answer.headers["Retry-After"]) <= 200
    sooner = Trouble("chat_limit", quota(now + 90), now + 90)
    assert told({B: sooner, C: limited}, A, B, C).usable_at == now + 90
    for known, members in (({B: limited}, (A, B, C)), ({}, (A, B)), ({B: Trouble("captcha", CaptchaRequired("x"))}, (A, B))):
        assert told(known, *members) is block                             # C is free, B is free, B is at no limit


def test_an_unknown_time_counts_as_a_quarter_of_an_hour_and_a_captcha_comes_last():
    now = time.time()
    one = turn(A, B, rules=ALL)
    one.next(), one.may_leave(CaptchaRequired("x")), one.next(), one.may_leave(quota())
    with pytest.raises(QuotaExhausted, match="a waits for a captcha") as caught:
        one.next()
    assert caught.value.usable_at == pytest.approx(now + 900, abs=5)
    assert 890 <= int(error_response(caught.value).headers["Retry-After"]) <= 905


def test_a_rate_limited_group_says_when_to_come_back_too():
    code = [Member(f"code-{x * 12}", x, CODE) for x in "ab"]
    one = turn(*code, rules=Rules(on=True, events=frozenset({"code_rate"})))
    for wait in (90, 30):
        one.next(), one.may_leave(CodeRateLimited("slow down", retry_after=wait))
    with pytest.raises(CodeRateLimited) as caught:
        one.next()
    assert 28 <= int(error_response(caught.value).headers["Retry-After"]) <= 30


# -- homes ----------------------------------------------------------------------------------------------


def say(*texts: str) -> list[dict]:
    return [{"role": "assistant" if n % 2 else "user", "content": text} for n, text in enumerate(texts)]


def test_a_conversation_goes_on_where_its_latest_known_reply_came_from():
    homes = Homes()
    homes.put("g", BROWSER, say("a"), "one")
    assert homes.get("g", BROWSER, say("a")) is None                      # nothing was answered yet
    assert homes.get("g", BROWSER, [{"role": "system", "content": "s"}, *say("a", "b", "c")]) == "one"
    homes.put("g", BROWSER, say("a", "b", "c"), "two")
    assert homes.get("g", BROWSER, say("a", "b", "c", "d", "e")) == "two"
    assert homes.get("g", BROWSER, say("a", "b", "other", "d", "e")) == "one"  # an edited turn: the longest known part
    assert homes.get("g", BROWSER, say("x", "b", "c")) is None


def test_the_same_history_in_two_groups_or_routes_has_two_homes():
    homes = Homes()
    homes.put("g", BROWSER, say("a"), "one")
    homes.put("h", BROWSER, say("a"), "two")
    assert homes.get("g", BROWSER, say("a", "b", "c")) == "one" and homes.get("h", BROWSER, say("a", "b", "c")) == "two"
    assert homes.get("g", CODE, say("a", "b", "c")) is None and homes.get("third", BROWSER, say("a", "b", "c")) is None


def test_homes_are_few_and_do_not_last():
    now = [0.0]
    homes = Homes(size=2, idle=100, clock=lambda: now[0])
    for text in "abc":
        homes.put("g", BROWSER, say(text), text)
    assert len(homes) == 2 and homes.get("g", BROWSER, say("a", "x")) is None
    now[0] = 99
    assert homes.get("g", BROWSER, say("b", "x")) == "b"                  # and used: it stays another 100 s
    now[0] = 101
    assert homes.get("g", BROWSER, say("b", "x")) == "b" and homes.get("g", BROWSER, say("c", "x")) is None


# -- what always holds ----------------------------------------------------------------------------------


def _limit(rng: random.Random, now: float) -> tuple[str, object, float | None]:
    back = rng.choice([None, now + rng.randint(1, 10_000)])
    return rng.choice([
        ("chat_limit", quota(back), back or now + 900), ("model_limit", model_limit(back), back or now + 900),
        ("upload_limit", UploadQuotaExhausted("u", recovers_at=back), back or now + 900),
        ("block", QwenBlocked("b", retry_after=60, retry_at=now + 60), now + 60), ("captcha", CaptchaRequired("c"), None)])


class Books:
    """When each account is back, kept apart from the turn: by account, for the whole of it and for each model."""

    def __init__(self) -> None:
        self.whole: dict[Member, float | None] = {}
        self.models: dict[tuple[Member, str], float] = {}

    def note(self, member: Member, exc: object, at: float | None, *, backup: bool = False) -> None:
        if isinstance(exc, ModelQuotaExhausted):
            self.models[member, exc.model if backup else "qwen4-max"] = at
        elif not isinstance(exc, UpstreamRejected):
            self.whole[member] = at

    def back(self, member: Member) -> float | None:
        times = [at for (m, _), at in self.models.items() if m == member]
        if member not in self.whole:
            return min(times, default=None)
        whole = self.whole[member]
        return whole if whole is None or not times else max(whole, min(times))

    def only_the_model(self, member: Member) -> bool:
        return member not in self.whole and (member, "qwen4-max") in self.models


def test_whatever_happens_the_rules_hold():
    """Random groups, rules, known limits and answers. The turn is driven as a server has to drive it."""
    now, seen = time.time(), {"answered": 0, "verdict": 0, "stayed": 0, "backup": 0, "again": 0, "in place": 0, "moved": 0}
    for seed in range(20_000):
        rng = random.Random(seed)
        everyone = [Member(f"browser-{n:012d}", str(n), enabled=rng.random() > 0.15) for n in range(6)]
        group = tuple(rng.sample(everyone, rng.randint(1, 5)))
        rules = Rules(True, frozenset(e for e in rotation.EVENTS if rng.random() > 0.2), rng.choice(rotation.ORDERS),
                      rng.random() > 0.5, True, rng.choice(rotation.CAPTCHA_MODES))
        known, books = {}, Books()
        for m in group:
            if not m.enabled:
                known[m] = Trouble("disabled", AccountDisabled("off"))
            elif rng.random() < 0.4:
                known[m] = Trouble(*_limit(rng, now))
                books.note(m, known[m].error, known[m].back_at)
        home = rng.choice([None, *(m.id for m in everyone)])              # also one of another group
        queue = ordered(group, rules, home, {m.id: rng.randint(0, 9) for m in everyone})
        own = next((m for m in queue if m.id == home and m.enabled), None) or first(queue)
        backup = rng.random() > 0.5
        one = Turn("g", queue, Ask("qwen4-max", backup=backup), rules, home=home, look=lambda m, _: known.get(m), clock=lambda: now)
        used: list[tuple[Member, bool]] = []                              # the account, and whether for a backup model
        error = None
        for _ in range(len(group) + 2):                                   # it always ends
            try:
                member = one.next()
            except Exception as exc:
                error, where = exc, "verdict"
                break
            used.append((member, one.backup))
            assert member in group and member.enabled, seed               # never outside the group
            assert len(set(used)) == len(used), seed                      # never the same model twice on an account
            if one.backup:                                                # once, and only where the conversation is
                assert backup and member is own and books.only_the_model(own), seed
                assert {m for m in group if m.enabled} <= {*(m for m, _ in used), *known}, seed
            answer = rng.random()
            if answer < 0.35:
                one.landed()
                _, late, _ = _limit(rng, now)                             # a limit in the middle of the answer
                assert not one.may_leave(late) and one.final(late) is late, seed
                with pytest.raises(RuntimeError):
                    one.next()                                            # never after output began
                where = "answered"
                break
            _, exc, at = _limit(rng, now) if answer < 0.9 else (None, UpstreamRejected("no"), None)
            before = one.backup
            if isinstance(exc, ModelQuotaExhausted) and not one.holds(exc) and one.backup and not before:
                books.note(member, exc, at)                               # the backup model answers in the same attempt
                used.append((member, True))
                assert member is own and len(set(used)) == len(used), seed
                seen["in place"] += 1
                at = now + rng.randint(1, 10_000)
                exc = ModelQuotaExhausted("backup", model="qwen3.8-max", recovers_at=at, said="so")
            elif before and isinstance(exc, ModelQuotaExhausted):
                exc.model = rng.choice(["qwen3.8-max", "qwen4-max"])
            books.note(member, exc, at, backup=one.backup)
            if not one.may_leave(exc):
                with pytest.raises(RuntimeError):
                    one.next()                                            # nor after it was not let go
                error, where = one.final(exc), "stayed"
                break
        else:
            pytest.fail(f"seed {seed}: the turn does not end")
        seen[where] += 1
        seen["backup"] += one.backup
        seen["again"] += len({m for m, _ in used}) < len(used)
        seen["moved"] += len({m for m, _ in used}) > 1
        if error is None:
            continue
        if where == "stayed" and event_of(exc) is None:
            assert error is exc, seed                                     # no limit: told as it is
            continue
        looked = set(group) if where == "verdict" else set(one.troubles)
        times = [at for m in looked if (at := books.back(m)) is not None]
        if where == "verdict" or len(looked) > 1:
            assert error.usable_at == (min(times) if times else None), seed   # the earliest time anything is back
            retry = error_response(error).headers.get("Retry-After")
            assert not times or 0 < int(retry) <= max(1, min(times) - now + 1), seed
    assert min(seen.values()) > 100, seen                                 # every way out was taken often


def test_groups_of_the_file_never_share_a_member():
    """What keeps two groups apart is accounts.py's check: with it, the members of two groups cannot meet."""
    with pytest.raises(accounts.ConfigError, match="one group at most"):
        configure(browser_account(ID_A, "work", 9223), groups=(Group("g", (ID_A,)), Group("h", (ID_A,))))
