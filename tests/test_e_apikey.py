from __future__ import annotations

import asyncio
import base64
import json

import pytest

from fakes import FakeTransport
from qwen_proxy.apikey import (
    KeyStore,
    account_id,
    jwt_expiry,
    looks_like_api_key,
    parse_api_key,
    pick_key,
)
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import AuthError, KeyExpired
from qwen_proxy.settings import Settings

NOW = 1_800_000_000.0


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwt(exp: float | None = NOW + 900, sub: str = "u1") -> str:
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    claims = {"sub": sub} if exp is None else {"sub": sub, "exp": exp}
    return f"{header}.{b64url(json.dumps(claims).encode())}.sig"


ACCESS = jwt()


# --- key forms ---------------------------------------------------------------

@pytest.mark.parametrize("form", [
    lambda a: base64.b64encode(f"{a}|refresh-1".encode()).decode(),
    lambda a: base64.urlsafe_b64encode(f"{a}|refresh-1".encode()).decode().rstrip("="),
    lambda a: f"{a}|refresh-1",
    lambda a: f"Bearer {a}|refresh-1",
    lambda a: "bearer " + base64.b64encode(f"{a}|refresh-1".encode()).decode(),
    lambda a: f"  {a}|refresh-1\n",
])
def test_pair_forms(form):
    assert parse_api_key(form(ACCESS)) == TokenPair(ACCESS, "refresh-1")


def test_bare_jwt_has_no_refresh():
    assert parse_api_key(ACCESS) == TokenPair(ACCESS, None)
    assert parse_api_key("Bearer " + ACCESS) == TokenPair(ACCESS, None)


@pytest.mark.parametrize("value", ["", "sk-1234567890", "qwen-proxy", "not|a-jwt", "eyJ.only-two", "eyJa..c",
                                   base64.b64encode(b"plain text").decode()])
def test_placeholders_are_not_keys(value):
    assert parse_api_key(value) is None
    assert not looks_like_api_key(value)


def test_looks_like_api_key():
    assert looks_like_api_key(ACCESS)
    assert looks_like_api_key(f"{ACCESS}|r")
    assert not looks_like_api_key(None)


def test_jwt_expiry():
    assert jwt_expiry(jwt(exp=123)) == 123.0
    assert jwt_expiry(jwt(exp=None)) is None
    assert jwt_expiry("garbage") is None
    assert jwt_expiry("a.!!!.c") is None


def test_account_id_is_stable_sha256():
    key = f"{ACCESS}|r"
    assert account_id(key) == account_id(f"Bearer {key} ")
    assert len(account_id(key)) == 64
    assert account_id(key) != account_id(f"{ACCESS}|other")


# --- pick_key ----------------------------------------------------------------

def test_pick_key_precedence():
    settings = Settings(api_key="configured")
    header_key = f"Bearer {ACCESS}|h"
    assert pick_key("body", header_key, None, settings) == "body"
    assert pick_key(None, header_key, None, settings) == f"{ACCESS}|h"
    assert pick_key(None, None, f"{ACCESS}|x", settings) == f"{ACCESS}|x"
    assert pick_key(None, "Bearer sk-placeholder", "qwen-proxy", settings) == "configured"
    assert pick_key("  ", None, None, Settings(token="alias")) == "alias"
    assert pick_key(None, "Bearer sk-x", None, Settings()) is None


# --- KeyStore ----------------------------------------------------------------

class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def test_fresh_token_is_not_refreshed():
    transport = FakeTransport()
    store = KeyStore(clock=Clock())
    pair = await store.access_token(f"{ACCESS}|r1", transport)
    assert pair == TokenPair(ACCESS, "r1")
    assert transport.called("refresh_tokens") == []


async def test_refresh_120s_before_expiry_keeps_refresh_token():
    new_access = jwt(exp=NOW + 2000, sub="new")
    transport = FakeTransport(refresh={"r1": TokenPair(new_access, None)})
    clock = Clock(NOW + 900 - 121)
    store = KeyStore(clock=clock)
    key = f"{ACCESS}|r1"
    assert (await store.access_token(key, transport)).access == ACCESS
    clock.now = NOW + 900 - 119
    pair = await store.access_token(key, transport)
    assert pair == TokenPair(new_access, "r1")
    assert transport.called("refresh_tokens") == [{"refresh_token": "r1"}]
    assert await store.access_token(key, transport) == pair
    assert len(transport.called("refresh_tokens")) == 1


async def test_force_refresh_after_401():
    new_access = jwt(sub="new")
    transport = FakeTransport(refresh={"r1": TokenPair(new_access, "r2")})
    store = KeyStore(clock=Clock())
    pair = await store.access_token(f"{ACCESS}|r1", transport, force_refresh=True)
    assert pair == TokenPair(new_access, "r2")


async def test_concurrent_forced_refreshes_refresh_once():
    transport = FakeTransport(refresh={"r1": TokenPair(jwt(sub="new"), "r1")})
    original = transport.refresh_tokens

    async def slow(refresh_token):
        await asyncio.sleep(0.01)
        return await original(refresh_token)

    transport.refresh_tokens = slow
    store = KeyStore(clock=Clock())
    key = f"{ACCESS}|r1"
    results = await asyncio.gather(*(store.access_token(key, transport, force_refresh=True) for _ in range(5)))
    assert len({r.access for r in results}) == 1
    assert len(transport.called("refresh_tokens")) == 1


async def test_refused_refresh_raises_key_expired():
    store = KeyStore(clock=Clock())
    with pytest.raises(KeyExpired):
        await store.access_token(f"{ACCESS}|dead", FakeTransport(), force_refresh=True)


async def test_bare_jwt_cannot_be_force_refreshed_but_is_used_when_expired():
    store = KeyStore(clock=Clock(NOW + 10_000))
    transport = FakeTransport()
    assert (await store.access_token(ACCESS, transport)).access == ACCESS
    with pytest.raises(KeyExpired):
        await store.access_token(ACCESS, transport, force_refresh=True)
    assert transport.called("refresh_tokens") == []


async def test_unparseable_key_is_auth_error():
    with pytest.raises(AuthError):
        await KeyStore().access_token("sk-nope", FakeTransport())


async def test_lru_keeps_max_keys():
    transport = FakeTransport(refresh={f"r{i}": TokenPair(jwt(sub=f"n{i}"), None) for i in range(4)})
    store = KeyStore(max_keys=2, clock=Clock())
    await store.access_token(f"{ACCESS}|r0", transport, force_refresh=True)  # r0 now holds a refreshed token
    await store.access_token(f"{ACCESS}|r1", transport)
    await store.access_token(f"{ACCESS}|r0", transport)                      # r0 most recent
    await store.access_token(f"{ACCESS}|r2", transport)                      # evicts r1
    assert len(store) == 2
    assert (await store.access_token(f"{ACCESS}|r0", transport)).access == jwt(sub="n0")
    # r1 was evicted, so it starts again from the key's own access token.
    assert (await store.access_token(f"{ACCESS}|r1", transport)).access == ACCESS
