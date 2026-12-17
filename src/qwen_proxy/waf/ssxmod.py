"""The ``ssxmod_itna`` / ``ssxmod_itna2`` cookies and their LZ encoder (spec §2.3).

Both cookies are ``"1-"`` followed by an LZString-style ``compressToBase64`` of a
``^``-separated row: the whole fingerprint for ``ssxmod_itna``, and a short
summary of it for ``ssxmod_itna2``. The base64 alphabet is Aliyun's own
(:data:`ALPHABET`) and the trailing ``=`` padding is dropped.

Public API: lz_encode, ssxmod_cookies.
"""

from __future__ import annotations

import random
import time

# Imported by name: the package re-exports a FUNCTION called `fingerprint`.
from .fingerprint import FIELD_SEPARATOR, TIMESTAMP_FIELD, parse_fingerprint

__all__ = ["ALPHABET", "COOKIE_PREFIX", "ITNA2_FIELDS", "lz_encode", "ssxmod_cookies"]

#: Aliyun's alphabet, quoted as it ships: 65 characters, of which 6-bit codes
#: only ever reach the first 64. '=' is a data symbol here, not padding.
ALPHABET = "DGi0YA7BemWnQjCl4_bR3f8SKIF9tUz/xhr2oEOgPpac=61ZqwTudLkM5vHyNXsVJ"
COOKIE_PREFIX = "1-"
_BITS_PER_CHAR = 6

#: Fingerprint indices copied into ssxmod_itna2; None means a literal from
#: :data:`_ITNA2_LITERALS` at the same position.
ITNA2_FIELDS: tuple[int | None, ...] = (
    0, 1, 23, None, None, None, None, None, None, None, None, 32, 33, None, None, None, None, None,
)
_ITNA2_LITERALS: dict[int, str] = {
    3: "0", 4: "", 5: "0", 6: "", 7: "", 8: "0", 9: "0", 10: "0",
    13: "0", 14: "0", 15: "0", 16: "0", 17: "0",
}


class _BitWriter:
    """Packs values LSB-first into ``_BITS_PER_CHAR``-bit symbols of :data:`ALPHABET`."""

    def __init__(self) -> None:
        self.out: list[str] = []
        self._value = 0
        self._filled = 0

    def write(self, value: int, width: int) -> None:
        for _ in range(width):
            self._value = (self._value << 1) | (value & 1)
            value >>= 1
            self._advance()

    def _advance(self) -> None:
        self._filled += 1
        if self._filled == _BITS_PER_CHAR:
            self.out.append(ALPHABET[self._value])
            self._value = 0
            self._filled = 0

    def flush(self) -> str:
        # Zero bits are shifted in until one more symbol is emitted - always at
        # least one, even on a symbol boundary; the decoder stops at the marker.
        filled = len(self.out)
        while len(self.out) == filled:
            self._value <<= 1
            self._advance()
        return "".join(self.out)


def lz_encode(text: str) -> str:
    """LZString ``compressToBase64`` over :data:`ALPHABET`, without ``=`` padding.

    Characters below U+0100 are emitted as an 8-bit literal, the rest as 16-bit;
    repeated substrings become dictionary references, and ``2`` ends the stream.
    """
    writer = _BitWriter()
    dictionary: dict[str, int] = {}
    pending: set[str] = set()      # entries whose literal has not been emitted yet
    dict_size = 3
    num_bits = 2
    enlarge_in = 2
    window = ""

    def emit(entry: str) -> None:
        nonlocal enlarge_in, num_bits
        if entry in pending:
            code = ord(entry[0])
            if code < 256:
                writer.write(0, num_bits)
                writer.write(code, 8)
            else:
                writer.write(1, num_bits)
                writer.write(code, 16)
            pending.discard(entry)
            enlarge_in -= 1
            if enlarge_in == 0:
                enlarge_in = 1 << num_bits
                num_bits += 1
        else:
            writer.write(dictionary[entry], num_bits)
        enlarge_in -= 1
        if enlarge_in == 0:
            enlarge_in = 1 << num_bits
            num_bits += 1

    for char in text:
        if char not in dictionary:
            dictionary[char] = dict_size
            dict_size += 1
            pending.add(char)
        candidate = window + char
        if candidate in dictionary:
            window = candidate
            continue
        if window:
            emit(window)
        dictionary[candidate] = dict_size
        dict_size += 1
        window = char

    if window:
        emit(window)
    writer.write(2, num_bits)
    return writer.flush()


def ssxmod_cookies(
    fp: str,
    *,
    rng: random.Random | None = None,
    now_ms: int | None = None,
) -> dict[str, str]:
    """Encode ``fp`` into the two cookies, with fresh noise fields and ``now`` in field 33."""
    source = rng or random.Random()
    stamp = int(time.time() * 1000) if now_ms is None else now_ms
    fields = parse_fingerprint(fp)

    plugins = fields[16].split("|", 1)[0]
    fields[16] = f"{plugins}|{source.randint(0, 0xFFFFFFFF)}"
    for index in (17, 18, 31, 34):
        fields[index] = str(source.randint(0, 0xFFFFFFFF))
    fields[36] = str(source.randint(10, 100))
    fields[TIMESTAMP_FIELD] = str(stamp)

    summary = [
        _ITNA2_LITERALS[position] if index is None else fields[index]
        for position, index in enumerate(ITNA2_FIELDS)
    ]
    separator = FIELD_SEPARATOR
    return {
        "ssxmod_itna": COOKIE_PREFIX + lz_encode(separator.join(fields)),
        "ssxmod_itna2": COOKIE_PREFIX + lz_encode(separator.join(summary)),
    }
