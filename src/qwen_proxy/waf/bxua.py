"""The ``bx-ua`` request header (spec §2.3).

``bx-ua`` is ``"231!"`` plus base64 of the fingerprint payload, AES-128-CBC with
PKCS#7 padding. Key and IV are derived from the fingerprint itself
(``sha256(fp)``), so a recipient that knows the fingerprint can read it back -
that is what :func:`decode_bx_ua` does, and what the tests check.

Public API: bx_ua, decode_bx_ua.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import time
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..errors import InvalidRequest
from .fingerprint import parse_fingerprint

__all__ = ["VERSION", "PREFIX", "bx_ua", "decode_bx_ua"]

VERSION = "231"
PREFIX = VERSION + "!"
_BLOCK = 16


def _key_iv(seed: str) -> tuple[bytes, bytes]:
    digest = hashlib.sha256(seed.encode()).digest()
    return digest[:_BLOCK], digest[_BLOCK:32]


def _pad(data: bytes) -> bytes:
    fill = _BLOCK - len(data) % _BLOCK
    return data + bytes([fill]) * fill


def _unpad(data: bytes) -> bytes:
    if not data or data[-1] < 1 or data[-1] > _BLOCK or len(data) % _BLOCK:
        raise InvalidRequest("bx-ua payload is not PKCS#7 padded")
    return data[: -data[-1]]


def _payload(fp: str, ts: int, rnd: int) -> dict[str, Any]:
    fields = parse_fingerprint(fp)
    return {
        "v": VERSION,
        "ts": ts,
        "fp": fp,
        "d": {
            "deviceId": fields[0],
            "sdkVer": fields[1],
            "lang": fields[5],
            "tz": fields[6],
            "platform": fields[10],
            "renderer": fields[12],
            "mode": fields[23],
            "vendor": fields[28],
        },
        "rnd": rnd,
        "seq": 1,
        "cs": hashlib.md5(f"{fp}{ts}{rnd}".encode()).hexdigest()[:8],
    }


def bx_ua(fp: str, *, now_ms: int | None = None, rng: random.Random | None = None) -> str:
    """Build a fresh ``bx-ua`` value for ``fp``. One per request: ``ts`` and ``rnd`` move."""
    source = rng or random.Random()
    ts = int(time.time() * 1000) if now_ms is None else now_ms
    body = json.dumps(_payload(fp, ts, source.randint(1000, 9999)), separators=(",", ":")).encode()
    key, iv = _key_iv(fp)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    blob = encryptor.update(_pad(body)) + encryptor.finalize()
    return PREFIX + base64.b64encode(blob).decode()


def decode_bx_ua(value: str, fp: str) -> dict[str, Any]:
    """Decrypt a ``bx-ua`` value with ``fp`` and return its payload."""
    if not value.startswith(PREFIX):
        raise InvalidRequest(f"bx-ua must start with {PREFIX!r}")
    key, iv = _key_iv(fp)
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    blob = base64.b64decode(value[len(PREFIX) :])
    plain = decryptor.update(blob) + decryptor.finalize()
    return json.loads(_unpad(plain).decode())
