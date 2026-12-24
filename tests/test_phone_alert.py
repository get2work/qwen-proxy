"""Text-only manual verification alerts. No browser, listener or ntfy service."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from fakes import FakeBackend
from qwen_proxy import captcha, phone_alert
from qwen_proxy.errors import QwenBlocked
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_captcha import FakePage

TOPIC = "https://notify.example.org/SECRETunpredictabletopic"


class Publisher:
    def __init__(self):
        self.sessions = []
        self.posts = []
        self.result = 200
        self.started = asyncio.Event()
        self.cancelled = False

    @asynccontextmanager
    async def session(self, **options):
        self.sessions.append(options)
        yield self

    @asynccontextmanager
    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        self.started.set()
        if isinstance(self.result, Exception):
            raise self.result
        if self.result is None:
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        yield SimpleNamespace(status=self.result)


@pytest.fixture(autouse=True)
async def publisher(monkeypatch):
    fake = Publisher()
    monkeypatch.setattr(aiohttp, "ClientSession", fake.session)
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState())
    monkeypatch.setattr(captcha, "_POLL", 0.001)
    yield fake
    captcha.CAPTCHA.unblock()
    await phone_alert.close()


@pytest.fixture
def settings():
    settings = Settings(ntfy_url=TOPIC, captcha_sound=False, captcha_focus=False,
                        public_url="https://SECRET.example.org", api_key="SECRETkey")
    set_settings(settings)
    return settings


async def test_only_first_handoff_per_episode(settings, publisher, monkeypatch):
    monkeypatch.setattr(FakePage, "target_id", "tab", raising=False)      # the same one for every page object

    async def waiter():
        await captcha.wait_for_human(FakePage(["puzzle", "puzzle", None]))

    await asyncio.gather(waiter(), waiter())
    assert captcha.CAPTCHA.count == 1 and len(publisher.posts) == 1
    await waiter()
    assert captcha.CAPTCHA.count == 2 and len(publisher.posts) == 2
    assert publisher.posts == [(TOPIC, {"headers": {"Title": "CAPTCHA needed"},
                                        "data": "Please complete verification in Chrome.",
                                        "allow_redirects": False})] * 2
    options = publisher.sessions[0]
    assert 0 < options["timeout"].total <= 5
    assert options["trust_env"] is False and isinstance(options["cookie_jar"], aiohttp.DummyCookieJar)
    assert options.get("auth") is None and options.get("proxy") is None
    assert options.get("headers") is None and options.get("cookies") is None
    assert "User-Agent" in options["skip_auto_headers"]


async def test_no_alert_for_automatic_success_or_block(monkeypatch, settings, publisher):
    settings.captcha_solve = True
    monkeypatch.setattr(captcha, "_probe", AsyncMock(return_value={}))
    monkeypatch.setattr(captcha, "_auto_solve", AsyncMock(return_value=True))
    await captcha.wait_for_human(FakePage(["slider", None]))
    assert captcha.CAPTCHA.last_outcome == "auto-solved"
    with pytest.raises(QwenBlocked):
        await captcha.wait_for_human(FakePage(["block"]))
    assert captcha.CAPTCHA.blocked
    captcha.CAPTCHA.unblock()
    settings.block_backoff = 0
    await captcha.wait_for_human(FakePage(["block", None]))
    await asyncio.sleep(0)
    assert not publisher.sessions


@pytest.mark.parametrize("topic", ["", "http://notify.example.org/SECRETtopic", TOPIC + "?SECRET=1"])
async def test_disabled_or_invalid_never_posts(settings, publisher, topic, caplog):
    settings.ntfy_url = topic
    assert not await phone_alert.send(settings, test=True)
    await captcha.wait_for_human(FakePage(["puzzle", None]))
    await asyncio.sleep(0)
    assert not publisher.sessions and "SECRET" not in caplog.text


@pytest.mark.parametrize("target, tunnel, port, ui, expected", [
    ("verify", "10.77.0.5/24", 42813, True, "http://10.77.0.5:42813/ui#verify"),
    ("verify", "10.77.0.5/24", 0, True, None),
    ("verify", "10.77.0.5/24", None, True, None),
    ("verify", "10.77.0.5/24", 8090, False, None),
    ("verify", "", 8090, True, None),
    ("verify", "203.0.113.5/24", 8090, True, None),
    ("jump", "", 0, False, "https://app.jumpdesktop.com/"),
    ("jump", "10.77.0.5/24", 8090, True, "https://app.jumpdesktop.com/"),
    ("none", "10.77.0.5/24", 8090, True, None),
    ("https://SECRET.invalid", "10.77.0.5/24", 8090, True, None),
])
async def test_explicit_test_and_click_allowlist(settings, publisher, target, tunnel, port, ui, expected):
    settings.ntfy_target = target
    settings.wireguard, settings.port, settings.ui = tunnel, port, ui
    assert await phone_alert.send(settings, test=True)
    [(url, request)] = publisher.posts
    assert url == TOPIC and "SECRET" not in str(request)
    assert "test" in request["headers"]["Title"].lower() and "test" in request["data"].lower()
    assert request["headers"].get("Click") == expected
    assert ("Click" in request["headers"]) == bool(expected)


@pytest.mark.parametrize("target, click", [("verify", "http://10.77.0.5:8090/ui#verify/browser-0123456789ab"),
                                           ("jump", "https://app.jumpdesktop.com/"), ("none", None)])
@pytest.mark.parametrize("login", [False, True])
async def test_an_alert_for_an_added_account_names_it_by_its_id_only(settings, publisher, target, click, login):
    settings.ntfy_target, settings.wireguard = target, "10.77.0.5/24"
    account = SimpleNamespace(id="browser-0123456789ab", label="SECRETlabel")
    phone_alert.schedule(settings, account, login=login)
    await asyncio.sleep(0)
    [(url, request)] = publisher.posts
    assert url == TOPIC and request["headers"].get("Click") == click and "SECRET" not in str(request)
    assert request["headers"]["Title"] == ("Login needed" if login else "CAPTCHA needed")
    assert request["data"] == ("Please log in to Qwen in Chrome." if login else "Please complete verification in Chrome.")


@pytest.mark.parametrize("result", [302, 429, 503, OSError(TOPIC), asyncio.TimeoutError(TOPIC)])
async def test_failure_is_private_and_never_retried(settings, publisher, result, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    publisher.result = result
    assert not await phone_alert.send(settings)
    assert len(publisher.posts) == 1
    await captcha.wait_for_human(FakePage(["puzzle", None]))
    await asyncio.sleep(0)
    assert captcha.CAPTCHA.last_outcome == "solved" and len(publisher.posts) == 2
    assert "SECRET" not in caplog.text + str(capsys.readouterr())


async def test_scheduling_error_does_not_fail_waiter(settings, publisher, monkeypatch, caplog):
    def unavailable(work):
        raise RuntimeError(TOPIC)

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_task", unavailable)
        await captcha.wait_for_human(FakePage(["puzzle", None]))
    assert captcha.CAPTCHA.last_outcome == "solved" and not publisher.sessions
    assert "SECRET" not in caplog.text


async def test_stalled_post_does_not_hold_waiter_and_is_cancelled_on_shutdown(settings, publisher):
    settings.port = 0
    settings.ui = False
    publisher.result = None
    app = create_app(backend_factory=FakeBackend)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(captcha.wait_for_human(FakePage(["puzzle", None])), 1)
        await asyncio.wait_for(publisher.started.wait(), 1)
        assert not publisher.cancelled and not captcha.CAPTCHA.pending
        assert len(phone_alert._tasks) == 1
        # A new episode is independent even if the previous POST hasn't finished.
        waiter = asyncio.create_task(captcha.wait_for_human(FakePage(["puzzle"])))
        publisher.started.clear()
        try:
            await asyncio.wait_for(publisher.started.wait(), 1)
        finally:
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
        assert not publisher.cancelled and len(phone_alert._tasks) == 2
    assert publisher.cancelled and not phone_alert._tasks
