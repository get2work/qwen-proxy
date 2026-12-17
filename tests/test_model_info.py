"""Context windows for /v1/models, pinned against real /api/v2/models/ answers.

``fixtures/models/live_models.json`` is the logged-in list and ``guest_models.json`` the
anonymous one, both from 2026-12-17 with user ids and request ids removed.
"""

import json
from pathlib import Path

import pytest

from qwen_proxy.model_info import (
    BUILTIN_LIMITS,
    DEFAULT_CONTEXT,
    ModelLimits,
    context_for,
    entry_for,
    largest_context,
    live_entries,
    model_card,
    parse_overrides,
)
from qwen_proxy.models import DEFAULT_MODEL, FALLBACK_MODELS, expand_variants

FIXTURES = Path(__file__).parent / "fixtures" / "models"
LIVE = json.loads((FIXTURES / "live_models.json").read_text(encoding="utf-8"))
GUEST = json.loads((FIXTURES / "guest_models.json").read_text(encoding="utf-8"))
ENTRIES = live_entries(LIVE)

CONTEXT_FIELDS = ("context_length", "context_window", "max_context_length", "max_input_tokens")


def test_the_live_list_is_parsed_in_every_shape():
    ids = ["qwen3.7-plus", "qwen4-max", "qwen3.8-max", "qwen3.8-omni-flash", "qwen3.7-max", "qwen3.5-omni-plus"]
    assert list(ENTRIES) == ids
    assert list(live_entries(LIVE["data"])) == ids
    assert list(live_entries(LIVE["data"]["data"])) == ids
    assert live_entries(ENTRIES) == ENTRIES
    assert list(live_entries(GUEST)) == ["qwen3.7-plus", "qwen3.8-max"]
    for nothing in (None, {}, [], "x", {"data": None}, {"success": False, "status": 401}):
        assert live_entries(nothing) == {}


def test_default_model_gets_its_live_numbers():
    limits = context_for(DEFAULT_MODEL, entry_for(DEFAULT_MODEL, ENTRIES))
    assert limits == ModelLimits(1_000_000, 131_072, "live")


@pytest.mark.parametrize(
    ("model_id", "context", "max_output"),
    [
        ("qwen4-max", 1_000_000, 131_072),
        ("qwen3.8-max", 1_000_000, 131_072),
        ("qwen3.8-omni-flash", 1_000_000, 131_076),  # max_generation_length, not the summary one
        ("qwen3.7-max", 1_000_000, 65_536),          # the thinking budget (81920) is not the output
        ("qwen3.7-plus", 1_000_000, 65_536),
        ("qwen3.5-omni-plus", 262_144, 65_536),
    ],
)
def test_live_numbers_per_model(model_id, context, max_output):
    assert context_for(model_id, ENTRIES[model_id]) == ModelLimits(context, max_output, "live")


def test_builtin_table_matches_the_capture():
    assert set(BUILTIN_LIMITS) == set(ENTRIES)
    for model_id, entry in ENTRIES.items():
        live = context_for(model_id, entry)
        assert BUILTIN_LIMITS[model_id] == ModelLimits(live.context, live.max_output, "builtin")
    assert set(BUILTIN_LIMITS) <= set(FALLBACK_MODELS)


def test_variants_resolve_to_their_base():
    for model_id in [*expand_variants(["qwen4-max"]), "qwen4-max@my-app", "qwen4-max-thinking@x", "QWEN4-MAX-search"]:
        assert entry_for(model_id, ENTRIES) is ENTRIES["qwen4-max"]
        assert context_for(model_id, entry_for(model_id, ENTRIES)).context == 1_000_000
        assert context_for(model_id, None) == BUILTIN_LIMITS["qwen4-max"]
    assert context_for("qwen3.5-omni-plus-thinking", None).context == 262_144


def test_live_beats_the_builtin_table():
    entry = json.loads(json.dumps(ENTRIES["qwen4-max"]))
    entry["info"]["meta"]["max_context_length"] = 2_000_000
    assert context_for("qwen4-max", entry) == ModelLimits(2_000_000, 131_072, "live")


def test_entry_without_limits_falls_back():
    entry = {"id": "qwen4-max", "info": {"meta": {"max_context_length": "n/a"}}}
    assert context_for("qwen4-max", entry) == BUILTIN_LIMITS["qwen4-max"]
    assert context_for("other", {"id": "other"}).source == "default"


def test_overrides_win():
    overrides = parse_overrides("qwen4-max=962000;*=200000")
    assert context_for("qwen4-max", ENTRIES["qwen4-max"], overrides=overrides) == ModelLimits(962_000, 131_072, "override")
    assert context_for("qwen4-max-thinking@p", None, overrides=overrides).context == 962_000
    # An exact variant override beats the base one.
    exact = {"qwen4-max": 900_000, "qwen4-max-search": 500_000}
    assert context_for("qwen4-max-search", None, overrides=exact).context == 500_000
    assert context_for("qwen4-max-thinking", None, overrides=exact).context == 900_000


def test_wildcard_only_replaces_the_default():
    overrides = parse_overrides("*=200000")
    assert context_for("qwen3.8-max", ENTRIES["qwen3.8-max"], overrides=overrides).source == "live"
    assert context_for("qwen3.5-plus", None, overrides=overrides) == ModelLimits(200_000, None, "override")


def test_unknown_model_gets_the_default():
    assert context_for("qwen3.5-plus", None) == ModelLimits(DEFAULT_CONTEXT, None, "default")
    assert context_for("no-such-model", entry_for("no-such-model", ENTRIES)).source == "default"
    for model_id in FALLBACK_MODELS:
        limits = context_for(model_id, None)
        assert limits.context >= DEFAULT_CONTEXT
        assert limits.source in ("builtin", "default")


def test_card_has_every_field_name():
    card = model_card("qwen4-max-thinking", entry_for("qwen4-max-thinking", ENTRIES), created=123)
    assert (card["id"], card["object"], card["created"], card["owned_by"]) == ("qwen4-max-thinking", "model", 123, "qwen-proxy")
    for field in CONTEXT_FIELDS:
        assert card[field] == 1_000_000
    assert card["top_provider"] == {"context_length": 1_000_000, "max_completion_tokens": 131_072}
    assert card["max_output_tokens"] == card["max_completion_tokens"] == 131_072
    assert card["context_source"] == "live"
    assert card["capabilities"] == {
        "vision": True, "document": True, "video": True, "audio": True, "thinking": True, "search": True,
    }
    assert card["architecture"] == {"input_modalities": ["text", "image", "video"], "output_modalities": ["text"]}
    json.dumps(card)


def test_card_without_a_live_list():
    card = model_card("qwen3.5-plus", None, overrides={"*": 200_000})
    for field in CONTEXT_FIELDS:
        assert card[field] == 200_000
    assert card["top_provider"] == {"context_length": 200_000, "max_completion_tokens": None}
    assert "max_output_tokens" not in card and "capabilities" not in card and "architecture" not in card
    assert model_card("qwen4-max", None)["context_length"] == 1_000_000


def test_cards_for_the_whole_listing():
    cards = [model_card(i, entry_for(i, ENTRIES)) for i in expand_variants(ENTRIES)]
    assert {c["context_source"] for c in cards} == {"live"}
    fallback = [model_card(i, None) for i in expand_variants(FALLBACK_MODELS)]
    assert all(c["context_length"] >= DEFAULT_CONTEXT for c in fallback)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", {}),
        (None, {}),
        ("qwen4-max=962000;*=200000", {"qwen4-max": 962_000, "*": 200_000}),
        (" qwen4-max = 962_000 , *=200k\nqwen3.5-plus=1M ", {"qwen4-max": 962_000, "*": 200_000, "qwen3.5-plus": 1_000_000}),
        ("a=1;;b=2;", {"a": 1, "b": 2}),
    ],
)
def test_parse_overrides(text, expected):
    assert parse_overrides(text) == expected


@pytest.mark.parametrize("text", ["qwen4-max", "=5", "a=", "a=lots", "a=-5", "a=0", "a=1.5m", "a=1g"])
def test_parse_overrides_rejects_bad_pairs(text):
    with pytest.raises(ValueError, match="bad context length"):
        parse_overrides(text)


def test_largest_context():
    assert largest_context(LIVE) == ("qwen3.7-plus", 1_000_000)   # ties keep the list order
    assert largest_context(LIVE, overrides={"qwen3.8-max": 2_000_000}) == ("qwen3.8-max", 2_000_000)
    assert largest_context(None) == ("qwen4-max", 1_000_000)
    assert largest_context({"success": False}) == ("qwen4-max", 1_000_000)
