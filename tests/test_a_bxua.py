"""Lane A: the bx-ua header (spec §2.3), pinned against tests/fixtures/a/bxua.json."""

from __future__ import annotations

import base64
import hashlib
import json
import random
from pathlib import Path

import pytest

from qwen_proxy.errors import InvalidRequest
from qwen_proxy.waf.bxua import PREFIX, bx_ua, decode_bx_ua
from qwen_proxy.waf.fingerprint import fingerprint

FIXTURES = Path(__file__).parent / "fixtures" / "a"
GOLDEN = json.loads((FIXTURES / "bxua.json").read_text(encoding="utf-8"))


class _FixedRng(random.Random):
    """Returns one captured ``rnd`` value, so the whole envelope can be reproduced."""

    def __init__(self, value: int) -> None:
        super().__init__(0)
        self._value = value

    def randint(self, a: int, b: int) -> int:  # type: ignore[override]
        return self._value


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: c["payload"]["cs"])
def test_value_matches_the_golden_vector(case: dict) -> None:
    """Same fingerprint, ts and rnd must give the captured header byte for byte."""
    value = bx_ua(case["fingerprint"], now_ms=case["payload"]["ts"], rng=_FixedRng(case["payload"]["rnd"]))
    assert value == case["value"]


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: c["payload"]["cs"])
def test_golden_vectors_decode_to_their_payload(case: dict) -> None:
    assert decode_bx_ua(case["value"], case["fingerprint"]) == case["payload"]


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: c["payload"]["cs"])
def test_key_and_iv_come_from_sha256_of_the_fingerprint(case: dict) -> None:
    digest = hashlib.sha256(case["fingerprint"].encode()).digest()
    assert digest[:16].hex() == case["key"]
    assert digest[16:32].hex() == case["iv"]


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: c["payload"]["cs"])
def test_checksum_is_md5_of_fingerprint_ts_rnd(case: dict) -> None:
    payload = case["payload"]
    seed = f"{payload['fp']}{payload['ts']}{payload['rnd']}".encode()
    assert hashlib.md5(seed).hexdigest()[:8] == payload["cs"]


def test_payload_shape_and_derived_fields() -> None:
    fp = fingerprint(platform="win64", locale="en-US")
    fields = fp.split("^")
    payload = decode_bx_ua(bx_ua(fp, now_ms=1_700_000_000_000), fp)
    assert sorted(payload) == ["cs", "d", "fp", "rnd", "seq", "ts", "v"]
    assert payload["v"] == "231"
    assert payload["ts"] == 1_700_000_000_000
    assert payload["fp"] == fp
    assert payload["seq"] == 1
    assert 1000 <= payload["rnd"] <= 9999
    assert payload["d"] == {
        "deviceId": fields[0],
        "sdkVer": fields[1],
        "lang": "en-US",
        "tz": "480",
        "platform": "Win32",
        "renderer": fields[12],
        "mode": "P",
        "vendor": "Google Inc.",
    }


def test_envelope_is_the_version_prefix_plus_base64_blocks() -> None:
    fp = fingerprint()
    value = bx_ua(fp)
    assert value.startswith(PREFIX) == value.startswith("231!")
    blob = base64.b64decode(value[len(PREFIX) :])
    assert len(blob) % 16 == 0


@pytest.mark.parametrize("case", GOLDEN, ids=lambda c: c["payload"]["cs"])
def test_json_is_compact_and_in_the_captured_key_order(case: dict) -> None:
    assert json.dumps(case["payload"], separators=(",", ":")) == case["plaintext"]


def test_deterministic_for_a_fixed_clock_and_rng_but_fresh_otherwise() -> None:
    fp = fingerprint()
    first = bx_ua(fp, now_ms=1_700_000_000_000, rng=random.Random(5))
    again = bx_ua(fp, now_ms=1_700_000_000_000, rng=random.Random(5))
    assert first == again
    assert bx_ua(fp, now_ms=1_700_000_000_001, rng=random.Random(5)) != first
    assert bx_ua(fp, now_ms=1_700_000_000_000, rng=random.Random(6)) != first


def test_a_different_fingerprint_cannot_decode_it() -> None:
    fp = fingerprint()
    value = bx_ua(fp)
    with pytest.raises(Exception):
        decode_bx_ua(value, fingerprint())


def test_bad_input_is_rejected() -> None:
    fp = fingerprint()
    with pytest.raises(InvalidRequest):
        decode_bx_ua(bx_ua(fp)[4:], fp)
    with pytest.raises(InvalidRequest):
        bx_ua("short^fingerprint")
