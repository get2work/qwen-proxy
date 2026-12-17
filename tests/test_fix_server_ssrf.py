"""Review fix: an image URL to upload is fetched only from public addresses, and only up to a size limit."""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi.testclient import TestClient

from fakes import FakeTransport
from qwen_proxy import upload as upload_mod
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import UploadSource
from qwen_proxy.errors import InvalidRequest
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.upload import upload

STS = {"success": True, "data": {
    "file_url": "https://oss.example/x?sig", "file_id": "f", "bucketname": "b", "file_path": "p",
    "access_key_id": "a", "access_key_secret": "s", "security_token": "t"}}
STS_ROUTE = ("POST", "/api/v2/files/getstsToken")


def transport(kind: str = "http") -> FakeTransport:
    return FakeTransport(kind=kind, json_routes={STS_ROUTE: STS})  # type: ignore[arg-type]


@pytest.mark.parametrize("kind", ["http", "browser"])
@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8090/v1/models", "http://10.1.2.3/x.png", "http://169.254.169.254/latest/meta-data/",
    "http://192.168.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "http://localhost/",
])
async def test_private_destinations_are_refused(url, kind):
    t = transport(kind)
    with pytest.raises(InvalidRequest, match="private, loopback or link-local"):
        await upload(t, UploadSource(url=url), token=None)
    assert t.calls == []


async def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch):
    async def resolve(host, port):
        return ["93.184.216.34", "10.0.0.7"] if host == "intranet.example" else ["93.184.216.34"]

    monkeypatch.setattr(upload_mod, "_resolve", resolve)
    t = transport()
    with pytest.raises(InvalidRequest, match="10.0.0.7"):
        await upload(t, UploadSource(url="https://intranet.example/cat.png"), token=None)
    assert t.calls == []


def test_server_refuses_an_image_url_on_the_lan():
    set_settings(Settings(browser=False))
    t = transport()
    backend = QwenClient(t)
    with TestClient(create_app(backend_factory=lambda: backend), base_url="http://127.0.0.1:8090") as client:
        response = client.post("/v1/images/edits", json={"prompt": "p", "image": "http://10.0.0.5/admin"})
    assert response.status_code == 400 and "10.0.0.5" in response.json()["error"]["message"]
    assert t.calls == []


# -- the guarded download (QWEN_BROWSER=0) against a local server posing as a public one ----------


@pytest.fixture
async def site(monkeypatch):
    async def ok(_request):
        return web.Response(body=b"\x89PNG\r\n\x1a\nimg", content_type="image/png")

    async def redirect_out(_request):
        raise web.HTTPFound("http://10.0.0.1/secret")

    async def redirect_rebound(_request):
        raise web.HTTPFound("http://rebound.test/secret")

    async def big(_request):
        return web.Response(body=b"x" * 100)

    async def streamed(request):
        response = web.StreamResponse()
        await response.prepare(request)
        for _ in range(10):
            await response.write(b"y" * 10)
        return response

    app = web.Application()
    for path, handler in (("/ok.png", ok), ("/out", redirect_out), ("/rebound", redirect_rebound),
                          ("/big", big), ("/streamed", streamed)):
        app.router.add_get(path, handler)
    server = TestServer(app, host="127.0.0.1", port=0)
    await server.start_server()
    names = {"pub.test": ["127.0.0.1"], "rebound.test": ["192.168.7.7"]}

    async def resolve(host, port):
        return names.get(host, [host])  # an IP literal resolves to itself

    # Only for this test: 127.0.0.1 plays a public address.
    monkeypatch.setattr(upload_mod, "_resolve", resolve)
    monkeypatch.setattr(upload_mod, "_public_address", lambda address: address == "127.0.0.1")
    yield f"http://pub.test:{server.port}"
    await server.close()


async def test_guarded_download_connects_through_the_checked_address(site):
    t = transport()
    obj = await upload(t, UploadSource(url=site + "/ok.png"), token=None)
    assert obj["file_type"] == "image/png" and obj["name"] == "ok.png"
    assert t.called("send_raw")[0]["body"] == b"\x89PNG\r\n\x1a\nimg"  # the OSS PUT; no GET went through send_raw


@pytest.mark.parametrize(("path", "blocked"), [("/out", "10.0.0.1"), ("/rebound", "192.168.7.7")])
async def test_redirects_to_private_addresses_are_refused(site, path, blocked):
    t = transport()
    with pytest.raises(InvalidRequest, match=blocked):
        await upload(t, UploadSource(url=site + path), token=None)
    assert t.calls == []


@pytest.mark.parametrize("path", ["/big", "/streamed"])
async def test_downloads_are_size_limited(site, monkeypatch, path):
    monkeypatch.setattr(upload_mod, "MAX_DOWNLOAD_BYTES", 50)
    t = transport()
    with pytest.raises(InvalidRequest, match="larger than"):
        await upload(t, UploadSource(url=site + path), token=None)
    assert t.calls == []
