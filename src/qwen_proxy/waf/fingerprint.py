"""The 37-field browser fingerprint the WAF artefacts are built from (spec §2.3).

The fingerprint is a ``^``-separated row of 37 fields describing a browser. Most
fields are fixed for a given device template; six carry per-session noise and one
carries the current time (see :data:`RANDOM_FIELDS` / :data:`TIMESTAMP_FIELD`).
``ssxmod.ssxmod_cookies`` re-randomises exactly those.

Public API: FINGERPRINT_FIELDS, PRESETS, fingerprint, parse_fingerprint.
"""

from __future__ import annotations

import random
import time

from ..errors import InvalidRequest

__all__ = [
    "FINGERPRINT_FIELDS",
    "FIELD_SEPARATOR",
    "PRESETS",
    "RANDOM_FIELDS",
    "TIMESTAMP_FIELD",
    "fingerprint",
    "parse_fingerprint",
]

FINGERPRINT_FIELDS = 37
FIELD_SEPARATOR = "^"

#: Field 16 is ``pluginCount|<rand32>``; the others hold a bare 32-bit number,
#: except field 36, a small 10..100 value.
RANDOM_FIELDS: tuple[int, ...] = (16, 17, 18, 31, 34, 36)
TIMESTAMP_FIELD = 33

_HEX = "0123456789abcdef"
_UINT32 = 0xFFFFFFFF

PRESETS: dict[str, dict[str, dict[str, str]]] = {
    "platform": {
        "macIntel": {
            "platform": "MacIntel",
            "renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)|Google Inc. (Apple)",
            "vendor": "Google Inc.",
        },
        "macM1": {
            "platform": "MacIntel",
            "renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)|Google Inc. (Apple)",
            "vendor": "Google Inc.",
        },
        "win64": {
            "platform": "Win32",
            "renderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3080 Direct3D11 vs_5_0 ps_5_0, D3D11)|Google Inc. (NVIDIA)",
            "vendor": "Google Inc.",
        },
        "linux": {
            "platform": "Linux x86_64",
            "renderer": "ANGLE (Intel, Mesa Intel(R) UHD Graphics 630, OpenGL 4.6)|Google Inc. (Intel)",
            "vendor": "Google Inc.",
        },
    },
    "screen": {
        "1470x956": {"screen": "1470|956|283|797|158|0|1470|956|1470|798|0|0"},
        "1920x1080": {"screen": "1920|1080|283|1080|158|0|1920|1080|1920|922|0|0"},
        "2560x1440": {"screen": "2560|1440|283|1440|158|0|2560|1440|2560|1282|0|0"},
        "1440x900": {"screen": "1440|900|283|900|158|0|1440|900|1440|742|0|0"},
        "1536x864": {"screen": "1536|864|283|864|158|0|1536|864|1536|706|0|0"},
    },
    "locale": {
        "zh-CN": {"language": "zh-CN", "timezone_offset": "-480"},
        "zh-TW": {"language": "zh-TW", "timezone_offset": "-480"},
        "en-US": {"language": "en-US", "timezone_offset": "480"},
        "ja-JP": {"language": "ja-JP", "timezone_offset": "-540"},
        "ko-KR": {"language": "ko-KR", "timezone_offset": "-540"},
    },
}

DEFAULT_PLATFORM = "macIntel"
DEFAULT_SCREEN = "1470x956"
DEFAULT_LOCALE = "zh-CN"

# Field values that never vary with platform, screen or locale. The remaining
# indices are filled in by _row(); 0, the random fields and 33 are generated.
_STATIC_FIELDS: dict[int, str] = {
    1: "websdk-2.3.15d",
    2: "1765348410850",
    3: "91",
    4: "1|15",
    7: "16705151|12791",
    9: "5",
    11: "10",
    13: "30|30",
    14: "0",
    15: "28",
    19: "1",
    20: "0",
    21: "1",
    22: "0",
    23: "P",
    24: "0",
    25: "0",
    26: "0",
    27: "416",
    29: "8",
    30: "-1|0|0|0|0",
    32: "11",
    35: "0",
}
_PLUGIN_COUNT = "5"


def _preset(group: str, name: str | None, default: str) -> dict[str, str]:
    options = PRESETS[group]
    chosen = default if name is None else name
    if chosen not in options:
        raise InvalidRequest(f"unknown {group} preset {chosen!r}; expected one of {', '.join(options)}")
    return options[chosen]


def _rand32(rng: random.Random) -> str:
    return str(rng.randint(0, _UINT32))


def _device_id(rng: random.Random) -> str:
    return "".join(rng.choice(_HEX) for _ in range(20))


def fingerprint(
    *,
    platform: str | None = None,
    screen: str | None = None,
    locale: str | None = None,
    rng: random.Random | None = None,
    now_ms: int | None = None,
) -> str:
    """Build a fresh fingerprint row.

    ``rng`` and ``now_ms`` are injected by tests; by default a new device id,
    fresh noise fields and the current time are used.
    """
    source = rng or random.Random()
    stamp = int(time.time() * 1000) if now_ms is None else now_ms
    device = _preset("platform", platform, DEFAULT_PLATFORM)
    size = _preset("screen", screen, DEFAULT_SCREEN)
    tongue = _preset("locale", locale, DEFAULT_LOCALE)

    fields = dict(_STATIC_FIELDS)
    fields[0] = _device_id(source)
    fields[5] = tongue["language"]
    fields[6] = tongue["timezone_offset"]
    fields[8] = size["screen"]
    fields[10] = device["platform"]
    fields[12] = device["renderer"]
    fields[28] = device["vendor"]
    fields[16] = f"{_PLUGIN_COUNT}|{_rand32(source)}"
    for index in (17, 18, 31, 34):
        fields[index] = _rand32(source)
    fields[36] = str(source.randint(10, 100))
    fields[TIMESTAMP_FIELD] = str(stamp)
    return FIELD_SEPARATOR.join(fields[i] for i in range(FINGERPRINT_FIELDS))


def parse_fingerprint(fp: str) -> list[str]:
    """Split a fingerprint into its 37 fields. Raises InvalidRequest on a wrong shape."""
    fields = fp.split(FIELD_SEPARATOR)
    if len(fields) != FINGERPRINT_FIELDS:
        raise InvalidRequest(f"a fingerprint has {FINGERPRINT_FIELDS} fields, got {len(fields)}")
    return fields
