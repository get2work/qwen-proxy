"""Review fix: allowed origins get CORS (preflight + Access-Control-Allow-Origin); origins are parsed strictly."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from qwen_proxy.client import QwenClient
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.server.app import create_app
from test_fix_server_guard import MODELS, fresh_state  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen, qwen_sse

BASE = "http://127.0.0.1:8090"
PREFLIGHT = {"access-control-request-method": "POST", "access-control-request-headers": "content-type, authorization"}


def client_for(settings: Settings) -> TestClient:
    set_settings(settings)
    backend = QwenClient(FakeQwen(qwen_sse("hello"), json_routes=MODELS))
    return TestClient(create_app(backend_factory=lambda: backend), base_url=BASE)


@pytest.mark.parametrize("origin", ["https://app.example", "http://localhost:5173", "http://[::1]:3000"])
def test_preflight_of_an_allowed_origin_is_answered(origin):
    with client_for(Settings(allowed_origins=("https://app.example",))) as client:
        response = client.options("/v1/chat/completions", headers={"origin": origin, **PREFLIGHT})
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == origin
    assert "POST" in response.headers["access-control-allow-methods"]
    assert response.headers["access-control-allow-headers"] == "content-type, authorization"
    assert "Origin" in response.headers["vary"]


def test_preflight_of_a_foreign_origin_is_refused():
    with client_for(Settings(allowed_origins=("https://app.example",))) as client:
        response = client.options("/v1/chat/completions", headers={"origin": "https://evil.example", **PREFLIGHT})
    assert response.status_code == 403 and "access-control-allow-origin" not in response.headers


def test_allowed_origin_gets_the_header_on_the_real_request():
    with client_for(Settings(allowed_origins=("https://app.example",))) as client:
        allowed = client.post("/v1/chat/completions", headers={"origin": "https://app.example"},
                              json={"messages": [{"role": "user", "content": "hi"}]})
        plain = client.get("/v1/models")
    assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-origin" not in plain.headers  # API clients send no Origin


@pytest.mark.parametrize("origin", [
    "http://localhost:8090.evil.com", "http://localhost:99999", "http://localhost:80/path", "http://user@localhost",
    "http://localhost:8090:1", "ftp://localhost", "http://127.0.0.1:x",
])
def test_malformed_loopback_looking_origins_are_refused(origin):
    with client_for(Settings()) as client:
        response = client.get("/health", headers={"origin": origin})
    assert response.status_code == 403, origin


@pytest.mark.parametrize("origin", ["http://localhost:8090", "http://127.0.0.1", "https://LOCALHOST:443", "http://[::1]:5173"])
def test_well_formed_loopback_origins_pass(origin):
    with client_for(Settings()) as client:
        response = client.get("/health", headers={"origin": origin})
    assert response.status_code == 200 and response.headers["access-control-allow-origin"] == origin
