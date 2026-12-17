"""Review fix: only local API clients reach the server (Host, Origin, Content-Type) and no local file is read."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from fakes import FakeTransport
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server.app import create_app
from qwen_proxy.server.guard import loopback_host
from qwen_proxy.settings import Settings, set_settings
from test_integration_chat import FakeQwen, qwen_sse

BASE = "http://127.0.0.1:8090"
STS = {"success": True, "data": {
    "file_url": "https://oss.example/x?sig", "file_id": "f", "bucketname": "b", "file_path": "p",
    "access_key_id": "a", "access_key_secret": "s", "security_token": "t"}}
MODELS = {("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}]}}}


@pytest.fixture(autouse=True)
def fresh_state():
    CACHE.clear()
    PROJECTS.clear()
    yield
    CACHE.clear()
    PROJECTS.clear()


@pytest.fixture
def settings() -> Settings:
    value = Settings()
    set_settings(value)
    return value


@pytest.fixture
def qwen() -> FakeQwen:
    return FakeQwen(qwen_sse("hello"), json_routes={("POST", "/api/v2/files/getstsToken"): STS, **MODELS})


@pytest.fixture
def client(qwen, settings):
    backend = QwenClient(qwen)
    with TestClient(create_app(backend_factory=lambda: backend), base_url=BASE) as test_client:
        yield test_client


def uploads(qwen: FakeQwen) -> list[dict]:
    return [c for c in qwen.called("send_raw") if c["method"] == "PUT"] + qwen.called("fetch_json")


def chat_body() -> dict:
    return {"model": "qwen4-max", "messages": [{"role": "user", "content": "hi"}]}


# -- the reviewer's repro: a web page making the proxy upload a local file ---------------------


def test_cross_site_text_plain_upload_of_a_local_file_is_refused(client, qwen, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-BYTES")
    body = json.dumps({"prompt": "describe", "image": str(secret)})
    response = client.post("/v1/images/edits", content=body,
                           headers={"content-type": "text/plain", "origin": "https://evil.example"})
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden_origin"
    assert uploads(qwen) == []


def test_text_plain_json_body_is_415_even_without_origin(client, qwen):
    response = client.post("/v1/chat/completions", content=json.dumps(chat_body()), headers={"content-type": "text/plain"})
    assert response.status_code == 415 and response.json()["error"]["code"] == "unsupported_media_type"
    assert qwen.called("stream") == []


def test_form_post_from_another_site_is_refused(client, qwen):
    response = client.post("/v1/images/edits", data={"prompt": "p"}, files={"image": ("a.png", b"PNG", "image/png")},
                           headers={"origin": "https://evil.example"})
    assert response.status_code == 403 and uploads(qwen) == []


@pytest.mark.parametrize("image", ["{path}", "file:///{path}", "~/secret.txt"])
def test_local_file_path_in_json_is_refused(client, qwen, tmp_path, image):
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-BYTES")
    response = client.post("/v1/images/edits", json={"prompt": "p", "image": image.format(path=secret.as_posix())})
    assert response.status_code == 400 and "http(s) URL" in response.json()["error"]["message"]
    assert uploads(qwen) == []


def test_local_file_path_in_a_multipart_field_is_refused(client, qwen, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-BYTES")
    # The extra file part makes it multipart, so the path arrives as a plain form field.
    response = client.post("/v1/images/edits", data={"prompt": "p", "image": str(secret)},
                           files={"note": ("note.txt", b"", "text/plain")})
    assert response.status_code == 400 and uploads(qwen) == []


def test_url_encoded_form_is_415(client, qwen):
    response = client.post("/v1/images/edits", data={"prompt": "p", "image": "https://x/cat.png"})
    assert response.status_code == 415 and uploads(qwen) == []


# -- Host (DNS rebinding) ----------------------------------------------------------------------


@pytest.mark.parametrize("host", ["evil.example:8090", "evil.example", "127.0.0.1:9999", "192.168.1.5:8090",
                                  "127.0.0.1.evil.example:8090", "evil.example@127.0.0.1:8090"])
def test_bad_host_is_refused(client, qwen, host):
    response = client.post("/v1/chat/completions", json=chat_body(), headers={"host": host})
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden_host"
    assert qwen.called("stream") == []
    assert client.get("/health", headers={"host": host}).status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:8090", "localhost:8090", "[::1]:8090", "127.0.0.2:8090", "LOCALHOST:8090"])
def test_loopback_host_with_the_server_port_is_served(client, host):
    assert client.get("/health", headers={"host": host}).status_code == 200


def test_allowed_hosts_and_the_public_url_host(client, settings):
    assert client.get("/health", headers={"host": "box.lan:8090"}).status_code == 403
    settings.allowed_hosts = ("box.lan",)
    assert client.get("/health", headers={"host": "box.lan:8090"}).status_code == 200
    settings.allowed_hosts = ("box.lan:9000",)
    assert client.get("/health", headers={"host": "box.lan:8090"}).status_code == 403
    settings.allowed_hosts = ()
    settings.public_url = "https://qwen.example.com/"
    assert client.get("/health", headers={"host": "qwen.example.com"}).status_code == 200
    settings.public_url = None
    settings.allowed_hosts = ("*",)
    assert client.get("/health", headers={"host": "anything:1"}).status_code == 200


# -- Origin --------------------------------------------------------------------------------------


def test_enma_style_request_without_origin_works(client, qwen):
    response = client.post("/v1/chat/completions", json=chat_body(),
                           headers={"authorization": "Bearer sk-enma", "user-agent": "EnmaStudio/1.0"})
    assert response.status_code == 200 and response.json()["choices"][0]["message"]["content"] == "hello"
    assert client.get("/v1/models").status_code == 200


@pytest.mark.parametrize("origin", ["http://localhost:5173", "http://127.0.0.1:3000", "https://[::1]"])
def test_loopback_origin_is_allowed(client, origin):
    response = client.post("/v1/embeddings", json={"input": "a", "dimensions": 2}, headers={"origin": origin})
    assert response.status_code == 200


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost.evil.example", "file://"])
def test_foreign_origin_is_refused(client, origin):
    response = client.post("/v1/embeddings", json={"input": "a"}, headers={"origin": origin})
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden_origin"


def test_allowed_origins_setting(client, settings):
    headers = {"origin": "https://app.example"}
    assert client.get("/health", headers=headers).status_code == 403
    settings.allowed_origins = ("https://app.example/",)
    assert client.get("/health", headers=headers).status_code == 200


def test_refusals_are_logged(client, caplog):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.server"):
        client.get("/health", headers={"origin": "https://evil.example"})
    assert "refused GET /health" in caplog.text


def test_settings_read_the_new_keys():
    from qwen_proxy.settings import load_settings

    loaded = load_settings({"QWEN_PROXY_ALLOWED_HOSTS": "box.lan, 10.0.0.2:8090",
                            "QWEN_PROXY_ALLOWED_ORIGINS": "https://app.example"})
    assert loaded.allowed_hosts == ("box.lan", "10.0.0.2:8090")
    assert loaded.allowed_origins == ("https://app.example",)


@pytest.mark.parametrize(("name", "local"), [("localhost", True), ("a.localhost", True), ("127.9.9.9", True),
                                              ("[::1]", True), ("0.0.0.0", False), ("10.0.0.1", False)])
def test_loopback_host(name, local):
    assert loopback_host(name) is local


# -- HEAD /health --------------------------------------------------------------------------------


def test_head_health(client):
    response = client.head("/health")
    assert response.status_code == 200 and response.content == b""
