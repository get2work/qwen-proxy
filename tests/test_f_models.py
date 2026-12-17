import pytest

from qwen_proxy import contracts
from qwen_proxy.models import (
    DEFAULT_MODEL,
    FALLBACK_MODELS,
    VARIANT_SUFFIXES,
    ModelRef,
    expand_variants,
    parse_model_id,
)


def test_default_model_is_the_contract_default():
    assert DEFAULT_MODEL == contracts.DEFAULT_MODEL == "qwen4-max"
    assert DEFAULT_MODEL in FALLBACK_MODELS
    assert len(set(FALLBACK_MODELS)) == len(FALLBACK_MODELS)


def test_plain_id_has_no_overrides():
    assert parse_model_id("qwen3.5-plus") == ModelRef("qwen3.5-plus", None, None, None)


@pytest.mark.parametrize(
    ("model", "chat_type"),
    [
        ("m-deep-research", "deep_research"),
        ("m-deepresearch", "deep_research"),
        ("m-web-dev", "web_dev"),
        ("m-webdev", "web_dev"),
        ("m-full-stack", "web_dev"),
        ("m-fullstack", "web_dev"),
        ("m-artifacts", "artifacts"),
        ("m-artifact", "artifacts"),
        ("m-slides", "slides"),
        ("m-slide", "slides"),
        ("m-learn", "learn"),
        ("m-travel", "travel"),
        ("m-search", "search"),
        ("m-image", "t2i"),
        ("m-t2i", "t2i"),
        ("m-video", "t2v"),
        ("m-t2v", "t2v"),
    ],
)
def test_chat_type_suffixes(model, chat_type):
    ref = parse_model_id(model)
    assert (ref.base, ref.chat_type, ref.reasoning_effort) == ("m", chat_type, None)


def test_thinking_sets_high_effort_and_stacks_with_a_chat_type():
    assert parse_model_id("qwen4-max-thinking") == ModelRef("qwen4-max", None, "high", None)
    for model in ("qwen4-max-search-thinking", "qwen4-max-thinking-search"):
        assert parse_model_id(model) == ModelRef("qwen4-max", "search", "high", None)


@pytest.mark.parametrize(("model", "ref"), [
    ("qwen4-max-fast", ModelRef("qwen4-max", None, "low", None)),
    ("qwen4-max-nothink", ModelRef("qwen4-max", None, "none", None)),
    ("qwen4-max-fast@rt_sp", ModelRef("qwen4-max", None, "low", "rt_sp")),
    ("qwen4-max-search-nothink@rt_sp", ModelRef("qwen4-max", "search", "none", "rt_sp")),
    ("qwen4-max-FAST-search", ModelRef("qwen4-max", "search", "low", None)),
])
def test_fast_and_nothink_set_the_effort_like_thinking(model, ref):
    assert parse_model_id(model) == ref


def test_outermost_chat_type_suffix_wins():
    assert parse_model_id("m-search-web-dev").chat_type == "web_dev"
    assert parse_model_id("m-thinking-nothink").reasoning_effort == "none"


def test_project_splits_at_first_at_sign_before_suffixes():
    assert parse_model_id("qwen4-max-thinking@my-app") == ModelRef("qwen4-max", None, "high", "my-app")
    assert parse_model_id("m@a@b").project == "a@b"
    # The suffix grammar does not apply to the project part.
    assert parse_model_id("m@x-search") == ModelRef("m", None, None, "x-search")


def test_bare_at_gives_an_empty_project():
    assert parse_model_id("qwen4-max@").project == ""
    assert parse_model_id("qwen4-max@  ").project == ""


def test_suffix_alone_is_not_stripped_to_nothing():
    assert parse_model_id("-search").base == "-search"


def test_suffixes_are_case_insensitive_and_base_case_is_kept():
    assert parse_model_id("Qwen4-Max-SEARCH") == ModelRef("Qwen4-Max", "search", None, None)


def test_expand_variants_lists_base_then_every_suffix_without_duplicates():
    result = expand_variants(["a", "b", "a"])
    assert result[: 1 + len(VARIANT_SUFFIXES)] == ["a", *(f"a{s}" for s in VARIANT_SUFFIXES)]
    assert len(result) == 2 * (1 + len(VARIANT_SUFFIXES))
    assert set(VARIANT_SUFFIXES) == {
        "-search", "-thinking", "-search-thinking", "-fast", "-nothink", "-web-dev", "-deep-research", "-artifacts",
        "-slides",
    }


def test_every_listed_variant_parses_back_to_its_base():
    for model_id in expand_variants(["qwen3.5-plus"]):
        assert parse_model_id(model_id).base == "qwen3.5-plus"
