"""Lane A: the fingerprint row (spec §2.3), pinned against tests/fixtures/a/fingerprint.json."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from qwen_proxy.errors import InvalidRequest
from qwen_proxy.waf.fingerprint import (
    FINGERPRINT_FIELDS,
    PRESETS,
    RANDOM_FIELDS,
    TIMESTAMP_FIELD,
    fingerprint,
    parse_fingerprint,
)

FIXTURES = Path(__file__).parent / "fixtures" / "a"
GOLDEN = json.loads((FIXTURES / "fingerprint.json").read_text(encoding="utf-8"))


def test_has_37_fields_and_parses_back() -> None:
    fp = fingerprint()
    assert len(fp.split("^")) == FINGERPRINT_FIELDS == 37
    assert parse_fingerprint(fp) == fp.split("^")


def test_fixed_fields_match_the_golden_row() -> None:
    """Every field the captured generator never varied must be identical here."""
    fields = parse_fingerprint(fingerprint())
    for index, value in GOLDEN["constant_fields"].items():
        assert fields[int(index)] == value, f"field {index}"


def test_golden_row_parses_and_keeps_the_same_shape() -> None:
    sample = "^".join(GOLDEN["sample"])
    fields = parse_fingerprint(sample)
    assert fields[16].split("|")[0] == parse_fingerprint(fingerprint())[16].split("|")[0]
    assert fields[TIMESTAMP_FIELD].isdigit()


def test_random_fields_are_numeric_and_move() -> None:
    first = parse_fingerprint(fingerprint())
    second = parse_fingerprint(fingerprint())
    assert first[16].split("|")[1].isdigit()
    for index in (17, 18, 31, 34, 36):
        assert first[index].isdigit()
    assert first[0] != second[0]
    assert [first[i] for i in RANDOM_FIELDS] != [second[i] for i in RANDOM_FIELDS]
    assert 10 <= int(first[36]) <= 100


def test_device_id_is_20_hex_chars() -> None:
    device = parse_fingerprint(fingerprint())[0]
    assert len(device) == 20
    assert all(c in "0123456789abcdef" for c in device)


def test_injected_rng_and_clock_are_deterministic() -> None:
    args = dict(rng=random.Random(7), now_ms=1_700_000_000_000)
    first = fingerprint(**{**args, "rng": random.Random(7)})
    second = fingerprint(**{**args, "rng": random.Random(7)})
    assert first == second
    assert parse_fingerprint(first)[TIMESTAMP_FIELD] == "1700000000000"
    assert fingerprint(rng=random.Random(8), now_ms=1_700_000_000_000) != first


@pytest.mark.parametrize("platform", sorted(PRESETS["platform"]))
def test_platform_presets_land_in_fields_10_12_28(platform: str) -> None:
    fields = parse_fingerprint(fingerprint(platform=platform))
    preset = PRESETS["platform"][platform]
    assert fields[10] == preset["platform"]
    assert fields[12] == preset["renderer"]
    assert fields[28] == preset["vendor"]


def test_screen_and_locale_presets() -> None:
    fields = parse_fingerprint(fingerprint(screen="1920x1080", locale="en-US"))
    assert fields[8] == PRESETS["screen"]["1920x1080"]["screen"]
    assert fields[5] == "en-US"
    assert fields[6] == "480"


def test_captured_preset_rows_agree_field_by_field() -> None:
    """The captured platform/screen rows pin every non-random field.

    Fields 5 and 6 are skipped: the generator the fixtures came from ignored the
    locale option, so every captured row carries the default zh-CN/-480. The
    locale tables themselves are checked in test_locale_presets_match_capture.
    """
    random_fields = set(RANDOM_FIELDS) | {0, TIMESTAMP_FIELD, 5, 6}
    for case in GOLDEN["presets"]:
        mine = parse_fingerprint(
            fingerprint(platform=case["platform"], locale=case["locale"], screen=case["screen"])
        )
        for index, value in enumerate(case["fields"]):
            if index in random_fields:
                continue
            assert mine[index] == value, f"{case['platform']}/{case['locale']} field {index}"


def test_locale_presets_match_capture() -> None:
    captured = GOLDEN["language_presets"]
    assert sorted(PRESETS["locale"]) == sorted(captured)
    for name, preset in PRESETS["locale"].items():
        assert preset["language"] == captured[name]["language"]
        assert preset["timezone_offset"] == captured[name]["timezoneOffset"]


def test_platform_and_screen_presets_match_capture() -> None:
    platforms = GOLDEN["platform_presets"]
    assert sorted(PRESETS["platform"]) == sorted(platforms)
    for name, preset in PRESETS["platform"].items():
        assert preset["platform"] == platforms[name]["platform"]
        assert preset["renderer"] == platforms[name]["webglRenderer"]
        assert preset["vendor"] == platforms[name]["vendor"]
    screens = GOLDEN["screen_presets"]
    assert sorted(PRESETS["screen"]) == sorted(screens)
    for name, preset in PRESETS["screen"].items():
        assert preset["screen"] == screens[name]


def test_unknown_preset_is_an_invalid_request() -> None:
    with pytest.raises(InvalidRequest):
        fingerprint(platform="atari")
    with pytest.raises(InvalidRequest):
        fingerprint(screen="80x25")
    with pytest.raises(InvalidRequest):
        fingerprint(locale="xx-XX")


def test_parse_rejects_a_wrong_field_count() -> None:
    with pytest.raises(InvalidRequest):
        parse_fingerprint("a^b^c")
