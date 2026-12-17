"""Live test 3: auth.qwen.ai answered the key's refresh with HTTP 200 {success:false, code:Unauthorized,
"Token is revoked"}; the proxy said a generic 401 invalid_api_key and /v1/models served the built-in list.

Runs the REAL HttpTransport.refresh_tokens against a local aiohttp server, through the server app.
"""

from __future__ import annotations

import base64
import json
import logging
import time

import httpx
import pytest
from aiohttp import web

from qwen_proxy import apikey
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import KeyExpired, KeyRevoked, classify
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from fakes import FakeTransport

BASE = "http://127.0.0.1:8090"
REVOKED = {"success": False, "request_id": "r", "data": {"code": "Unauthorized", "details": "Token is revoked, please login again."}}


def jwt(exp: float) -> str:
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")  # noqa: E731
    return f"{part({'alg': 'HS256'})}.{part({'exp': int(exp)})}.sig"


def key(access_exp: float, refresh_exp: float) -> str:
    return base64.b64encode(f"{jwt(access_exp)}|{jwt(refresh_exp)}".encode()).decode()


@pytest.fixture
async def qwen():
    seen: list[str] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append(request.path)
        if request.path.endswith("/auths/refresh"):
            return web.json_response(REVOKED)  # HTTP 200, as seen live
        return web.json_response({"success": True, "data": {"data": [{"id": "qwen4-max"}]}})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", seen
    await runner.cleanup()


async def no_waf() -> dict[str, str]:
    return {}


@pytest.fixture
def keys(monkeypatch):
    store = apikey.KeyStore()
    monkeypatch.setattr(apikey, "KEYS", store)
    return store


async def test_revoked_refresh_is_a_clear_401_on_models_and_chat_and_logged_once(qwen, keys, caplog):
    base, seen = qwen
    now = time.time()
    set_settings(Settings(browser=False, api_key=key(now - 600, now + 30 * 86400)))
    transport = HttpTransport(base_url=base, refresh_url=base + "/api/v2/auths/refresh", waf_headers=no_waf)
    backend = QwenClient(transport)
    app = create_app(backend_factory=lambda: backend)
    try:
        with caplog.at_level(logging.WARNING):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
                models = await client.get("/v1/models")
                chat = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    finally:
        await transport.close()
    for response in (models, chat):
        error = response.json()["error"]
        assert response.status_code == 401 and error["code"] == "key_revoked", response.text
        assert error["type"] == "authentication_error"
        assert "revoked" in error["message"] and "bookmarklet" in error["message"] and "QWEN_BROWSER=1" in error["message"]
    assert seen.count("/api/v2/auths/refresh") == 1  # a revoked token is not asked again
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "revoked" in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].name == "qwen_proxy.apikey"


class Refusing(FakeTransport):
    def __init__(self, status):
        super().__init__()
        self.status = status

    async def refresh_tokens(self, refresh_token):
        self.calls.append(("refresh", refresh_token))
        raise KeyExpired("Qwen refused the refresh token", status=self.status)


@pytest.mark.parametrize("status", [200, 401, 403])
async def test_refusal_of_an_unexpired_refresh_token_is_key_revoked(status):
    now = time.time()
    store = apikey.KeyStore()
    with pytest.raises(KeyRevoked) as caught:
        await store.access_token(key(now + 900, now + 86400), Refusing(status), force_refresh=True)
    assert classify(caught.value).code == "key_revoked" and classify(caught.value).http_status == 401


async def test_an_expired_refresh_token_says_so_and_a_server_error_is_not_a_verdict():
    now = time.time()
    with pytest.raises(KeyExpired, match="expired on") as caught:
        await apikey.KeyStore().access_token(key(now + 900, now - 60), Refusing(200), force_refresh=True)
    assert not isinstance(caught.value, KeyRevoked)
    store, transport = apikey.KeyStore(), Refusing(500)
    k = key(now + 900, now + 86400)
    for _ in range(2):
        with pytest.raises(KeyExpired) as caught:
            await store.access_token(k, transport, force_refresh=True)
        assert not isinstance(caught.value, KeyRevoked)
    assert len([c for c in transport.calls if c[0] == "refresh"]) == 2  # asked again: no verdict on the key


async def test_a_valid_access_token_is_still_used_after_a_revocation():
    now = time.time()
    store, k = apikey.KeyStore(), key(now + 900, now + 86400)
    with pytest.raises(KeyRevoked):
        await store.access_token(k, Refusing(200), force_refresh=True)
    assert (await store.access_token(k, Refusing(200))).access == apikey.parse_api_key(k).access
    assert isinstance(apikey.parse_api_key(k), TokenPair)
