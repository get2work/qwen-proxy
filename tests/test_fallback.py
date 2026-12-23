import asyncio
import logging
from types import SimpleNamespace

import pytest

from qwen_proxy import contracts, errors
from qwen_proxy.fallback import (
    FALLBACK_REASONS,
    MAX_CHAIN,
    TEXT_CHAT_TYPES,
    AttemptPlan,
    FallbackRules,
    FallbackStats,
    Switch,
    parse_chain,
    parse_reasons,
    plan,
    reason_for,
)
from qwen_proxy.sse import raise_for_answer, raise_for_chunk

RULES = "qwen4-max=qwen3.7-max,qwen3.8-max;qwen3.7-max=qwen3.8-max;*=qwen3.8-max"


# -- parse_chain / chain_for ------------------------------------------------------


def test_plain_chain_applies_to_every_model():
    rules = parse_chain(" qwen3.7-max , qwen3.8-max ")
    assert rules == FallbackRules(default=("qwen3.7-max", "qwen3.8-max"))
    assert rules.chain_for("qwen4-max") == ["qwen3.7-max", "qwen3.8-max"]
    assert rules.chain_for("qwen3.7-max") == ["qwen3.8-max"]  # never the requested model


def test_rules_per_model_with_a_star_default():
    rules = parse_chain(RULES)
    assert rules.chain_for("qwen4-max") == ["qwen3.7-max", "qwen3.8-max"]
    assert rules.chain_for("qwen3.7-max") == ["qwen3.8-max"]
    assert rules.chain_for("qwen3.8-max") == []
    assert rules.chain_for("qwen3.5-plus") == ["qwen3.8-max"]
    assert rules.chain_for("QWEN4-MAX") == ["qwen3.7-max", "qwen3.8-max"]


def test_suffixes_and_project_are_carried_to_each_backup():
    rules = parse_chain(RULES)
    assert rules.chain_for("qwen4-max-thinking@proj") == ["qwen3.7-max-thinking@proj", "qwen3.8-max-thinking@proj"]
    assert rules.chain_for("qwen4-max-search-thinking") == ["qwen3.7-max-search-thinking", "qwen3.8-max-search-thinking"]
    assert rules.chain_for("  qwen3.7-max@my app ") == ["qwen3.8-max@my app"]
    assert rules.chain_for("qwen3.5-plus@x-search") == ["qwen3.8-max@x-search"]


def test_chain_is_deduped_and_capped():
    rules = parse_chain("a1,A1,b1,a1,c1,d1,e1,f1,g1")
    assert rules.chain_for("z1") == ["a1", "b1", "c1", "d1", "e1"]
    assert len(rules.chain_for("z1")) == MAX_CHAIN
    assert parse_chain("m1,a1,m1").chain_for("M1-thinking") == ["a1-thinking"]


def test_an_empty_rule_opts_a_model_out_of_the_star_rule():
    rules = parse_chain("qwen4-max=;*=qwen3.8-max")
    assert rules.chain_for("qwen4-max") == []
    assert rules.chain_for("qwen3.7-max") == ["qwen3.8-max"]


def test_rules_are_not_followed_transitively_so_they_cannot_loop():
    rules = parse_chain("a1=b1;b1=a1")
    assert rules.chain_for("a1") == ["b1"]
    assert rules.chain_for("b1") == ["a1"]


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_setting_means_no_backups(text):
    rules = parse_chain(text)
    assert not rules and rules.chain_for("qwen4-max") == []


@pytest.mark.parametrize(("text", "message"), [
    ("a1;b1", "';' only separates"),
    ("a1=b1=c1", "two '='"),
    ("=b1", "names no model"),
    ("a1=b1;c1", "rule 2 'c1' has no '='"),
    ("a1=b1;A1=c1", "has a rule already"),
    ("*=a1;*=b1", "'\\*' has a rule already"),
    ("qwen4-max-thinking=x1", "write the base model id"),
    ("a1=x1@p", "write the base model id"),
    ("a1=x1-search", "write the base model id"),
    ("a1=bad id", "is not a model id"),
    ("a1,*", "is not a model id"),
])
def test_bad_rules_are_value_errors_with_a_message(text, message):
    with pytest.raises(ValueError, match=message):
        parse_chain(text)


def test_parse_reasons():
    assert parse_reasons("") == parse_reasons("off") == parse_reasons(" OFF ") == parse_reasons(None) == frozenset()
    assert parse_reasons(" rate_limit , Refusal ") == {"rate_limit", "refusal"}
    assert parse_reasons(",".join(FALLBACK_REASONS)) == set(FALLBACK_REASONS)
    with pytest.raises(ValueError, match="unknown 'timeout'"):
        parse_reasons("rate_limit,timeout")


# -- reason_for -------------------------------------------------------------------


def _streamed(exc: errors.UpstreamStalled) -> errors.UpstreamStalled:
    exc.output = True
    return exc


@pytest.mark.parametrize(("exc", "reason"), [
    (errors.ModelUnavailable("x"), "unavailable"),
    (errors.RateLimited("x"), "rate_limit"),
    (errors.UpstreamRejected("Qwen rejected the request: Bad_Request: try again"), "upstream"),
    (errors.UpstreamRejected("creating a chat returned no id: {}"), "upstream"),
    (errors.QwenError("HTTP 502", status=502), "upstream"),
    (errors.QwenError("unexpected model list"), None),
    (errors.QwenError("HTTP 404", status=404), None),
    (errors.AuthError("x"), None),
    (errors.KeyExpired("x"), None),
    (errors.KeyRevoked("x"), None),
    (errors.CaptchaRequired("x"), None),
    (errors.InvalidRequest("x"), None),
    (errors.UnsupportedMediaType("x"), None),
    (errors.ProjectNotFound("x"), None),
    (errors.ProjectRoutingDisabled("x"), None),
    (errors.WafBlocked("x"), None),
    (errors.EmptyReply("x"), "upstream"),           # another model may answer
    (errors.UpstreamStalled("x"), "upstream"),      # before output; client.py sends it to a new chat
    (_streamed(errors.UpstreamStalled("x")), None),
    (errors.UpstreamTimeout("x"), None),              # the way to Qwen, not the model
    (errors.TransportError("x"), None),
    (errors.ConnectionLost("x"), None),
    (errors.UpstreamRejected("Qwen rejected the request: data_inspection_failed: Input data may contain "
                             "inappropriate content."), None),
    (errors.UpstreamRejected("Qwen rejected the request: 输入内容安全"), None),
    # A verdict that may be about what this model wrote: another model is tried (a judgement call).
    (errors.UpstreamRejected("Qwen rejected the request: x", details={"code": "内容安全"}), "upstream"),
    (errors.UpstreamRejected("Qwen rejected the request: data_inspection_failed: Output data may contain "
                             "inappropriate content."), "upstream"),
    (errors.QwenError("HTTP 500: risk control", status=500), None),
    (errors.QuotaExhausted("chat limit"), None),
    (errors.ModelQuotaExhausted("model limit", model="qwen4-max"), "rate_limit"),
    (errors.UpstreamRejected("forbidden", status=403), None),
    (errors.UpstreamRejected("downloading https://x/a.png failed: HTTP 404", status=404), None),
    (errors.UpstreamRejected("upload refused by Qwen: quota", status=400), None),
    (errors.UploadQuotaExhausted("Qwen's daily file-upload limit is reached"), None),
    (errors.QwenError("OSS upload failed: HTTP 503: busy", status=503), None),
    (asyncio.CancelledError(), None),
    (TimeoutError(), None),
    (ConnectionResetError(), None),
    (RuntimeError("bug"), None),
    (errors.ConfigError("bad"), None),
])
def test_reason_for(exc, reason):
    assert reason_for(exc) == reason


def test_nothing_falls_back_after_output():
    for exc in (errors.ModelUnavailable("x"), errors.RateLimited("x"), errors.UpstreamRejected("x")):
        assert reason_for(exc, output_started=True) is None


def _raised(call, *args):
    try:
        call(*args)
    except BaseException as exc:  # noqa: BLE001 - the error is the subject
        return exc
    raise AssertionError("did not raise")


@pytest.mark.parametrize(("source", "reason"), [
    ((raise_for_chunk, {"success": False, "data": {"code": "Not_Found", "details": "Model not found"}}), "unavailable"),
    ((raise_for_chunk, {"error": {"code": "RateLimited", "details": "too many"}}), "rate_limit"),
    ((raise_for_chunk, {"error": {"code": "Bad_Request", "details": "internal"}}), "upstream"),
    ((raise_for_chunk, {"error": {"code": "Unauthorized", "details": "token"}}), None),
    ((raise_for_chunk, {"error": {"code": "data_inspection_failed", "details": "risk"}}), "upstream"),
    ((raise_for_chunk, {"error": {"code": "data_inspection_failed", "details": "Input data may contain "
                                                                             "inappropriate content."}}), None),
    ((raise_for_answer, {"status": 500, "raw": "oops"}, "completion"), "upstream"),
    ((raise_for_answer, {"status": 429, "raw": ""}, "completion"), "rate_limit"),
    ((raise_for_answer, {"status": 401, "raw": ""}, "completion"), None),
    ((raise_for_answer, {"status": 400, "raw": "bad"}, "completion"), "upstream"),
])
def test_reason_for_the_errors_sse_really_raises(source, reason):
    assert reason_for(_raised(*source)) == reason


# -- plan -------------------------------------------------------------------------


def test_text_and_media_chat_types_cover_every_chat_type():
    media = {"t2i", "image_edit", "t2v"}
    assert set(TEXT_CHAT_TYPES) | media == set(contracts.CHAT_TYPES)
    assert not set(TEXT_CHAT_TYPES) & media


def test_backups_in_order_then_give_up():
    attempts = plan("qwen4-max", chat_type="t2t", fallback_models=RULES, fallback_on=None,
                    settings=SimpleNamespace(), refusal_retries=2)
    assert attempts.current == "qwen4-max" and not attempts.fell_back
    assert attempts.next("rate_limit") == "qwen3.7-max"
    assert attempts.next("refusal") == "qwen3.8-max"
    assert attempts.fell_back and attempts.current == "qwen3.8-max"
    assert attempts.next("unavailable") is None
    assert attempts.next("refusal") is None  # backups take refusals: no same-model retries after them
    assert attempts.attempts == ["qwen4-max", "qwen3.7-max", "qwen3.8-max"]
    assert [s.as_dict() for s in attempts.switches] == [
        {"from": "qwen4-max", "to": "qwen3.7-max", "reason": "rate_limit"},
        {"from": "qwen3.7-max", "to": "qwen3.8-max", "reason": "refusal"},
    ]


def test_a_variant_request_falls_back_to_variants():
    attempts = plan("qwen4-max-thinking@proj", chat_type="t2t", fallback_models=RULES, fallback_on="refusal",
                    refusal_retries=0)
    assert attempts.next("refusal") == "qwen3.7-max-thinking@proj"


def test_no_backups_refusal_retries_the_same_model():
    attempts = plan("qwen4-max", chat_type="t2t", fallback_models="", fallback_on="refusal,rate_limit",
                    refusal_retries=2)
    assert attempts.next("rate_limit") is None  # errors get no same-model retries here; client.py retries 429s
    assert attempts.next("refusal") == "qwen4-max"
    assert attempts.next("refusal") == "qwen4-max"
    assert attempts.next("refusal") is None
    assert attempts.switches[0] == Switch("qwen4-max", "qwen4-max", "refusal")


def test_reasons_not_listed_do_not_use_backups():
    attempts = plan("qwen4-max", chat_type="search", fallback_models=RULES, fallback_on="rate_limit",
                    refusal_retries=1)
    assert attempts.next("unavailable") is None
    assert attempts.next("upstream") is None
    assert attempts.next("refusal") == "qwen4-max"  # refusals are not backed up, so the same-model retry applies
    assert attempts.next("rate_limit") == "qwen3.7-max"
    assert attempts.next("rate_limit") == "qwen3.8-max"
    assert attempts.next("rate_limit") is None


def test_off_disables_backups_but_not_refusal_retries():
    attempts = plan("qwen4-max", chat_type="t2t", fallback_models=RULES, fallback_on="off", refusal_retries=1)
    assert attempts.backups == ()
    assert attempts.next("unavailable") is None
    assert attempts.next("refusal") == "qwen4-max"
    assert attempts.next("refusal") is None


@pytest.mark.parametrize(("model", "chat_type"), [
    ("qwen4-max", "t2i"), ("qwen4-max", "image_edit"), ("qwen4-max", "t2v"), ("qwen4-max", "tts"),
    ("qwen4-max-video", "t2t"), ("qwen4-max-image", None), ("qwen4-max", "something-new"),
])
def test_media_never_falls_back_or_retries(model, chat_type):
    attempts = plan(model, chat_type=chat_type, fallback_models=RULES, fallback_on="unavailable,refusal",
                    refusal_retries=3)
    assert attempts.backups == () and attempts.refusal_retries == 0
    for reason in FALLBACK_REASONS:
        assert attempts.next(reason) is None
    assert attempts.attempts == [model]


def test_refusal_retries_are_clamped():
    assert plan("m1", chat_type="t2t", fallback_models="", fallback_on="", refusal_retries=7).refusal_retries == 3
    assert plan("m1", chat_type="t2t", fallback_models="", fallback_on="", refusal_retries=-1).refusal_retries == 0


def test_settings_are_read_with_defaults_and_explicit_values_win():
    settings = SimpleNamespace(fallback_models="qwen3.8-max", fallback_on="unavailable", refusal_retries=0)
    attempts = plan("qwen4-max", settings=settings, chat_type="t2t")
    assert (attempts.backups, attempts.reasons, attempts.refusal_retries) == (("qwen3.8-max",), {"unavailable"}, 0)
    attempts = plan("qwen4-max", settings=settings, chat_type="t2t", fallback_models="qwen3.7-max",
                    fallback_on="refusal", refusal_retries=2)
    assert (attempts.backups, attempts.reasons, attempts.refusal_retries) == (("qwen3.7-max",), {"refusal"}, 2)
    bare = plan("qwen4-max", settings=SimpleNamespace(), chat_type="t2t")
    assert (bare.backups, bare.reasons, bare.refusal_retries) == ((), set(FALLBACK_REASONS), 1)


def test_settings_default_to_the_process_settings():
    attempts = plan("qwen4-max", chat_type="t2t")  # conftest isolates get_settings() from the real config
    assert attempts.requested == "qwen4-max" and attempts.refusal_retries in range(4)


def test_bad_settings_turn_fallback_off_instead_of_failing(caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.fallback"):
        attempts = plan("qwen4-max", chat_type="t2t", fallback_models="a1;b1", fallback_on="all", refusal_retries=1)
    assert attempts.backups == () and attempts.reasons == frozenset()
    assert attempts.next("refusal") == "qwen4-max"
    assert "Backup models are off" in caplog.text


def test_unknown_reason_is_an_error():
    with pytest.raises(ValueError, match="unknown fallback reason"):
        AttemptPlan("m1").next("timeout")


def test_stats_count_switches_for_health():
    stats = FallbackStats()
    attempts = plan("qwen4-max", chat_type="t2t", fallback_models="qwen3.8-max", fallback_on="rate_limit",
                    refusal_retries=1, stats=stats)
    attempts.next("rate_limit")
    attempts.next("refusal")
    assert stats.health() == {
        "by_reason": {"unavailable": 0, "rate_limit": 1, "upstream": 0, "refusal": 0},
        "retries": 1,
        "last": {"from": "qwen3.8-max", "to": "qwen3.8-max", "reason": "refusal"},
    }
    assert str(attempts.switches[0]) == "qwen4-max -> qwen3.8-max (rate_limit)"


def test_the_plan_never_repeats_a_backup():
    attempts = plan("a1", chat_type="t2t", fallback_models="b1,c1,a1,B1", fallback_on="upstream,refusal",
                    refusal_retries=3)
    tried = [attempts.next(r) for r in ("upstream", "refusal", "upstream", "refusal")]
    assert tried == ["b1", "c1", None, None]
