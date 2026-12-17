"""Lane A: the bx-umidtoken cache (spec §2.1). No network: a fake aiohttp session."""

from __future__ import annotations

import asyncio

import pytest

from qwen_proxy.errors import TransportError
from qwen_proxy.waf.midtoken import MidToken

def blob(token: str) -> str:
    """The shape of the collector's JS reply: the token inside an ``umx.wu(...)`` call."""
    return "!function(){umx.wu('" + token + "')}();"


class FakeSession:
    """Minimal stand-in for aiohttp.ClientSession: records calls, replies from a script."""

    def __init__(self, owner: "FakeNet") -> None:
        self._owner = owner

    async def __aenter__(self) -> "FakeSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def get(self, url: str) -> "FakeSession":
        self._owner.urls.append(url)
        return self

    async def text(self) -> str:
        reply = self._owner.replies.pop(0) if self._owner.replies else self._owner.default
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeNet:
    def __init__(self, *replies: object, default: str | None = None) -> None:
        self.replies: list[object] = list(replies)
        self.default = blob("tok") if default is None else default
        self.urls: list[str] = []

    def __call__(self) -> FakeSession:
        return FakeSession(self)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry pause is 1 s; tests must not wait it out."""
    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant)


async def test_fetches_once_and_reuses_the_token() -> None:
    net = FakeNet()
    token = MidToken(net)
    assert await token.get() == "tok"
    assert await token.get() == "tok"
    assert net.urls == [MidToken.URL]


async def test_refetches_after_max_uses() -> None:
    net = FakeNet(blob("first"), blob("second"))
    token = MidToken(net, max_uses=100)
    for _ in range(100):
        assert await token.get() == "first"
    assert token.uses == 100
    assert await token.get() == "second"
    assert token.uses == 1
    assert len(net.urls) == 2


async def test_default_max_uses_is_100() -> None:
    net = FakeNet(blob("a"), blob("b"))
    token = MidToken(net)
    values = [await token.get() for _ in range(101)]
    assert values[:100] == ["a"] * 100
    assert values[100] == "b"


async def test_one_fetch_under_concurrency() -> None:
    net = FakeNet()
    token = MidToken(net)
    results = await asyncio.gather(*(token.get() for _ in range(20)))
    assert results == ["tok"] * 20
    assert len(net.urls) == 1


async def test_alternative_marker_is_accepted() -> None:
    net = FakeNet("window.__fycb('other-token');")
    assert await MidToken(net).get() == "other-token"


async def test_two_attempts_then_success() -> None:
    net = FakeNet(ConnectionResetError("boom"), blob("late"))
    token = MidToken(net)
    assert await token.get() == "late"
    assert len(net.urls) == 2


async def test_gives_up_after_two_attempts() -> None:
    net = FakeNet(ConnectionResetError("boom"), ConnectionResetError("boom"), default="nothing useful")
    with pytest.raises(TransportError):
        await MidToken(net).get()
    assert len(net.urls) == MidToken.ATTEMPTS == 2


async def test_a_response_without_a_token_is_a_failure() -> None:
    net = FakeNet(default="<html>blocked</html>")
    with pytest.raises(TransportError):
        await MidToken(net).get()
    assert len(net.urls) == 2


async def test_attach_sets_the_header() -> None:
    headers = {"source": "web"}
    result = await MidToken(FakeNet()).attach(headers)
    assert result is headers
    assert headers == {"source": "web", "bx-umidtoken": "tok"}


async def test_attach_leaves_headers_alone_when_the_fetch_fails() -> None:
    headers = {"source": "web"}
    await MidToken(FakeNet(default="nope")).attach(headers)
    assert headers == {"source": "web"}
