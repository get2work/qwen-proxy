"""Review fix: user-supplied download URLs are refused when parsers could disagree, fetched in their
normalised form, size-capped while streaming, and not redirected inside the page."""

from __future__ import annotations

import pytest
from aiohttp import web

from fakes import FakeTransport
from qwen_proxy import upload as upload_mod
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.contracts import RawResponse, UploadSource
from qwen_proxy.errors import InvalidRequest, TransportError
from qwen_proxy.settings import Settings
from qwen_proxy.upload import MAX_DOWNLOAD_BYTES, upload
from test_b_browser import FakeChrome, Resp, fast, quiet_captcha  # noqa: F401
from test_c_http_transport import Upstream, fake_waf
from qwen_proxy.http_transport import HttpTransport

STS = {"file_url": "https://oss.example/x?sig", "file_id": "f", "bucketname": "b", "file_path": "p",
       "access_key_id": "a", "access_key_secret": "s", "security_token": "t"}
STS_ROUTE = ("POST", "/api/v2/files/getstsToken")


@pytest.fixture
def resolved(monkeypatch):
    """Every name resolves to a public address; IP literals to themselves (as getaddrinfo does)."""
    seen: list[str] = []

    async def resolve(host, port):
        seen.append(host)
        return [host] if host[:1].isdigit() or ":" in host else ["93.184.216.34"]

    monkeypatch.setattr(upload_mod, "_resolve", resolve)
    return seen


class Downloading(FakeTransport):
    async def send_raw(self, method, url, **kw):
        await super().send_raw(method, url, **kw)
        return RawResponse(200, {"Content-Type": "image/png"}, b"\x89PNG\r\n\x1a\n") if method == "GET" else RawResponse(200, {}, b"")


@pytest.mark.parametrize("url", [
    "http://127.0.0.1\\@example.com/x.png",      # urlsplit: example.com; Chrome: 127.0.0.1
    "http://example.com\\@127.0.0.1/x.png",
    "http://user:pw@example.com/x.png",
    "http://example.com@127.0.0.1/x.png",
    "http://ex ample.com/x.png",
    "http://example.com/x\t.png",
    "http://example.com%00.127.0.0.1/x.png",
    "http://example.com/x\x00.png",
])
async def test_ambiguous_urls_are_refused_before_anything_is_fetched(resolved, url):
    transport = Downloading(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    with pytest.raises(InvalidRequest):
        await upload(transport, UploadSource(url=url), token=None)
    assert transport.calls == []


async def test_the_normalised_url_is_fetched_with_a_cap_and_no_redirects(resolved):
    transport = Downloading(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    await upload(transport, UploadSource(url="HTTPS://Bücher.Example:8443/a/b.png?q=1#frag"), token=None)
    get = transport.called("send_raw")[0]
    assert get["url"] == "https://xn--bcher-kva.example:8443/a/b.png?q=1"
    assert get["max_bytes"] == MAX_DOWNLOAD_BYTES and get["follow_redirects"] is False
    assert resolved == ["xn--bcher-kva.example"]


async def test_unicode_digits_resolve_as_the_address_chrome_would_use(resolved):
    with pytest.raises(InvalidRequest, match="127.0.0.1"):
        await upload(Downloading(), UploadSource(url="http://\u2460\u2461\u2466.0.0.1/x.png"), token=None)


# -- BrowserTransport.send_raw ------------------------------------------------------------------------------


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


async def test_browser_download_passes_the_cap_and_redirect_mode_to_the_page(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    seen = {}

    def route(args):
        seen.update(args)
        return Resp(status=200, err="too_large")

    chrome.routes["https://img.example/big.png"] = route
    try:
        with pytest.raises(InvalidRequest, match="larger than 10 bytes"):
            await t.send_raw("GET", "https://img.example/big.png", max_bytes=10, follow_redirects=False)
        assert seen["max"] == 10 and seen["redirect"] == "error"
        chrome.routes["https://img.example/moved.png"] = Resp(status=0, err="Failed to fetch")
        with pytest.raises(TransportError, match="redirects are not followed"):
            await t.send_raw("GET", "https://img.example/moved.png", max_bytes=10, follow_redirects=False)
    finally:
        await t.close()


# -- HttpTransport.send_raw ---------------------------------------------------------------------------------


async def test_http_send_raw_stops_reading_past_the_cap():
    up = Upstream()

    async def big(_request):
        return web.Response(body=b"x" * 5000)

    up.routes[("GET", "/big")] = big
    await up.server.start_server()
    t = HttpTransport(base_url=up.url(), waf_headers=fake_waf)
    try:
        with pytest.raises(InvalidRequest, match="larger than 100 bytes"):
            await t.send_raw("GET", up.url() + "/big", max_bytes=100)
        assert (await t.send_raw("GET", up.url() + "/big", max_bytes=5000)).body == b"x" * 5000
    finally:
        await t.close()
        await up.server.close()
