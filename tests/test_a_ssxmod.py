"""Lane A: the LZ encoder and the ssxmod cookies (spec §2.3).

The golden files in tests/fixtures/a were captured from the previous
implementation (fixed inputs, recorded outputs); lz.json pins the encoder itself
and ssxmod.json pins the two cookie values for a known fingerprint row.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from qwen_proxy.errors import InvalidRequest
from qwen_proxy.waf.fingerprint import TIMESTAMP_FIELD, fingerprint, parse_fingerprint
from qwen_proxy.waf.ssxmod import ALPHABET, ITNA2_FIELDS, lz_encode, ssxmod_cookies

FIXTURES = Path(__file__).parent / "fixtures" / "a"
LZ_GOLDEN = json.loads((FIXTURES / "lz.json").read_text(encoding="utf-8"))
SSXMOD_GOLDEN = json.loads((FIXTURES / "ssxmod.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", LZ_GOLDEN, ids=lambda c: repr(c["text"])[:24])
def test_lz_encode_matches_the_golden_vectors(case: dict) -> None:
    assert lz_encode(case["text"]) == case["encoded"]


def test_golden_vectors_cover_empty_unicode_and_repeats() -> None:
    texts = [case["text"] for case in LZ_GOLDEN]
    assert "" in texts
    assert any(ord(c) > 255 for t in texts for c in t)
    assert any(len(t) > 30 for t in texts)


def test_encoder_uses_only_the_custom_alphabet() -> None:
    encoded = lz_encode("the quick brown fox jumps over the lazy dog" * 3)
    assert encoded
    # Only the first 64 symbols can appear: the quoted alphabet has a 65th char
    # that 6-bit codes never reach, and '=' is a DATA symbol here, not padding.
    assert set(encoded) <= set(ALPHABET[:64])
    assert len(ALPHABET) == 65 and len(set(ALPHABET)) == 65
    assert ALPHABET.index("=") < 64


def test_empty_text_encodes_to_the_alphabet_symbol_for_the_end_marker() -> None:
    assert lz_encode("") == ALPHABET[16] == "4"


def test_repeats_compress() -> None:
    assert len(lz_encode("a" * 64)) < len(lz_encode("abcdefgh"))


@pytest.mark.parametrize("case", SSXMOD_GOLDEN, ids=lambda c: str(c["timestamp"]))
def test_cookies_match_the_golden_pair_for_a_captured_row(case: dict) -> None:
    """Re-encoding the captured (already randomised) row must give the captured cookies."""
    fields = parse_fingerprint(case["raw"])
    rng = _FrozenRng(fields)
    cookies = ssxmod_cookies(case["raw"], rng=rng, now_ms=case["timestamp"])
    assert cookies["ssxmod_itna"] == case["itna"]
    assert cookies["ssxmod_itna2"] == case["itna2"]


class _FrozenRng(random.Random):
    """Replays the noise of a captured row, so re-encoding must reproduce its cookies."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__(0)
        self._values = [
            int(fields[16].split("|", 1)[1]),
            int(fields[17]),
            int(fields[18]),
            int(fields[31]),
            int(fields[34]),
            int(fields[36]),
        ]

    def randint(self, a: int, b: int) -> int:  # type: ignore[override]
        return self._values.pop(0)


def test_cookie_shape_and_prefix() -> None:
    cookies = ssxmod_cookies(fingerprint())
    assert sorted(cookies) == ["ssxmod_itna", "ssxmod_itna2"]
    for value in cookies.values():
        assert value.startswith("1-")
        assert set(value[2:]) <= set(ALPHABET)


def test_noise_fields_are_replaced_and_field_33_is_now() -> None:
    fp = fingerprint(now_ms=1_000)
    fields = parse_fingerprint(fp)
    rng = random.Random(3)
    first = ssxmod_cookies(fp, rng=random.Random(3), now_ms=2_000)
    again = ssxmod_cookies(fp, rng=random.Random(3), now_ms=2_000)
    assert first == again
    moved = ssxmod_cookies(fp, rng=rng, now_ms=2_001)
    assert moved != first
    assert fields[TIMESTAMP_FIELD] == "1000"


def test_itna2_summary_indices_follow_the_spec() -> None:
    assert ITNA2_FIELDS[:3] == (0, 1, 23)
    assert ITNA2_FIELDS[11:13] == (32, 33)
    assert len(ITNA2_FIELDS) == 18


def test_itna2_is_built_from_the_summary_row() -> None:
    case = SSXMOD_GOLDEN[0]
    fields = parse_fingerprint(case["raw"])
    summary = "^".join(
        [fields[0], fields[1], fields[23], "0", "", "0", "", "", "0", "0", "0",
         fields[32], str(case["timestamp"]), "0", "0", "0", "0", "0"]
    )
    assert summary == case["raw2"]
    assert "1-" + lz_encode(summary) == case["itna2"]


def test_a_malformed_fingerprint_is_rejected() -> None:
    with pytest.raises(InvalidRequest):
        ssxmod_cookies("not^a^fingerprint")
