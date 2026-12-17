"""Core request: `serve` attaches to or launches the browser at startup and logs the login state."""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi.testclient import TestClient

from fakes import FakeBackend, FakeTransport
from qwen_proxy import client as client_mod
from qwen_proxy.errors import TransportError
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings

BASE = "http://127.0.0.1:8090"


class StartingTransport(FakeTransport):
    def __init__(self, fail: bool = False, **kw):
        super().__init__(**kw)
        self.fail = fail
        self.starts = 0

    async def start(self) -> None:
        self.starts += 1
        if self.fail:
            raise TransportError("no Chrome, Chromium, Edge or Brave found")
        await super().start()


@pytest.fixture
def backend_of(monkeypatch):
    set_settings(Settings())

    def install(transport: FakeTransport) -> FakeBackend:
        backend = FakeBackend(fake_transport=transport)

        async def get_backend():
            return backend

        async def close_backend():
            pass

        monkeypatch.setattr(client_mod, "get_backend", get_backend)
        monkeypatch.setattr(client_mod, "close_backend", close_backend)
        return backend

    return install


def run(caplog) -> None:
    with caplog.at_level(logging.INFO, logger="qwen_proxy.server"):
        with TestClient(create_app(), base_url=BASE) as client:
            assert client.get("/health").status_code == 200
            client.portal.call(asyncio.sleep, 0.05)  # let the startup task finish


def test_startup_starts_the_browser_and_says_logged_in(backend_of, caplog):
    transport = backend_of(StartingTransport()).fake_transport
    run(caplog)
    # Nothing sent to Qwen's chat: only the read-only account settings GET (the model list is the backend's).
    assert transport.starts == 1
    assert [(c.method, c.args["method"], c.args["path"]) for c in transport.calls] == [
        ("fetch_json", "GET", "/api/v2/users/user/settings")]
    assert any(r.getMessage() == "browser ready: logged in as user" for r in caplog.records)


def test_startup_warns_when_the_browser_is_not_logged_in(backend_of, caplog):
    backend_of(StartingTransport(logged_in=False))
    run(caplog)
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.getMessage().startswith("not logged in: open the browser window and sign in")


def test_a_browser_that_cannot_start_is_logged_and_serving_goes_on(backend_of, caplog):
    transport = backend_of(StartingTransport(fail=True)).fake_transport
    run(caplog)
    [error] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "could not start the browser" in error.getMessage() and transport.starts == 1


def test_http_mode_starts_no_browser(backend_of, caplog):
    transport = backend_of(StartingTransport(kind="http")).fake_transport
    run(caplog)
    assert transport.starts == 0
