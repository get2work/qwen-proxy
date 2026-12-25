"""Lane C: HttpTransport against a local aiohttp server (no network; WAF headers injected)."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from qwen_proxy import http_transport
from qwen_proxy.contracts import Transport, TokenPair
from qwen_proxy.errors import (
    AuthError,
    CaptchaRequired,
    KeyExpired,
    QuotaExhausted,
    RateLimited,
    UpstreamRejected,
    UpstreamTimeout,
    WafBlocked,
)
from qwen_proxy.http_transport import FE_VERSION, HttpTransport

WAF = {"Cookie": "ssxmod_itna=1-x; qwen_age_verification=passed", "bx-ua": "231!fake", "bx-umidtoken": "mid",
       "bx-v": "2.5.37"}


async def fake_waf() -> dict[str, str]:
    return dict(WAF)


class Upstream:
    """A scripted chat.qwen.ai: handlers per (method, path); records every request."""

    def __init__(self):
        self.requests: list[dict] = []
        self.routes: dict[tuple[str, str], object] = {}
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self.server = TestServer(app)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.requests.append({"method": request.method, "path": request.path, "query": dict(request.query),
                              "headers": request.headers.copy(), "body": body})
        handler = self.routes.get((request.method, request.path))
        if handler is None:
            return web.Response(status=404, text="no route")
        return await handler(request)  # type: ignore[operator]

    def url(self) -> str:
        return str(self.server.make_url("")).rstrip("/")

    def last(self, path: str) -> dict:
        return [r for r in self.requests if r["path"] == path][-1]


@pytest.fixture
async def upstream():
    up = Upstream()
    await up.server.start_server()
    yield up
    await up.server.close()


@pytest.fixture
async def transport(upstream):
    t = HttpTransport(base_url=upstream.url(), refresh_url=upstream.url() + "/auth/refresh", waf_headers=fake_waf)
    yield t
    await t.close()


def json_answer(value, status=200):
    async def handler(_request):
        return web.json_response(value, status=status)
    return handler


def text_answer(text, status=200, content_type="text/plain"):
    async def handler(_request):
        return web.Response(text=text, status=status, content_type=content_type)
    return handler


def test_is_a_transport():
    t = HttpTransport()
    assert isinstance(t, Transport) and t.kind == "http"


async def test_fetch_json_sends_qwen_and_waf_headers(upstream, transport):
    upstream.routes[("POST", "/api/x")] = json_answer({"success": True, "data": {"ok": 1}})
    assert await transport.fetch_json("/api/x", {"a": 1}, token="tok") == {"success": True, "data": {"ok": 1}}
    req = upstream.last("/api/x")
    headers = req["headers"]
    assert headers["Authorization"] == "Bearer tok"
    assert headers["source"] == "web" and headers["version"] == FE_VERSION
    assert headers["bx-ua"] == "231!fake" and headers["bx-umidtoken"] == "mid" and headers["bx-v"] == "2.5.37"
    assert "ssxmod_itna=1-x" in headers["Cookie"] and "qwen_age_verification=passed" in headers["Cookie"]
    assert "Chrome/138" in headers["User-Agent"] and headers["X-Requested-With"] == "XMLHttpRequest"
    assert " GMT" in headers["timezone"] and len(headers["x-request-id"]) == 36
    assert json.loads(req["body"]) == {"a": 1}


async def test_no_token_means_no_bearer(upstream, transport):
    upstream.routes[("GET", "/api/y")] = json_answer({"success": True})
    await transport.fetch_json("/api/y", method="GET")
    assert "Authorization" not in upstream.last("/api/y")["headers"]


async def test_version_is_read_from_the_page(upstream, transport):
    upstream.routes[("GET", "/")] = text_answer('<script src="/static/qwen-chat-fe/0.9.1/main.js">', content_type="text/html")
    upstream.routes[("GET", "/api/y")] = json_answer({"success": True})
    await transport.fetch_json("/api/y", method="GET")
    assert upstream.last("/api/y")["headers"]["version"] == "0.9.1"


async def test_non_200_is_returned_as_failure_dict(upstream, transport):
    upstream.routes[("POST", "/api/x")] = text_answer("bad thing", status=400)
    assert await transport.fetch_json("/api/x", {}) == {"success": False, "status": 400, "raw": "bad thing"}


async def test_challenge_body_is_waf_blocked(upstream, transport):
    upstream.routes[("POST", "/api/x")] = text_answer("<html>aliyun_waf_aa</html>", content_type="text/html")
    with pytest.raises(WafBlocked):
        await transport.fetch_json("/api/x", {})


async def test_create_chat(upstream, transport):
    upstream.routes[("POST", "/api/v2/chats/new")] = json_answer({"success": True, "data": {"id": "chat-0009"}})
    chat_id = await transport.create_chat(model="m", chat_type="t2i", chat_mode="normal", token="t", project_id="p")
    assert chat_id == "chat-0009"
    body = json.loads(upstream.last("/api/v2/chats/new")["body"])
    assert body["models"] == ["m"] and body["project_id"] == "p" and body["chat_type"] == "t2i"


async def test_create_chat_failures(upstream, transport):
    upstream.routes[("POST", "/api/v2/chats/new")] = json_answer({"success": False, "data": {"code": "Bad"}})
    with pytest.raises(UpstreamRejected):
        await transport.create_chat(model="m", chat_type="t2t", chat_mode="guest", token=None, project_id=None)
    upstream.routes[("POST", "/api/v2/chats/new")] = text_answer("", status=401)
    with pytest.raises(AuthError):
        await transport.create_chat(model="m", chat_type="t2t", chat_mode="guest", token=None, project_id=None)


@pytest.mark.parametrize("status", [200, 400, 429])
async def test_the_chat_limit_met_by_create_chat(upstream, transport, status):
    body = {"success": False, "data": {"code": "quota_exhausted", "details": "limit", "recovery_time": 90}}
    upstream.routes[("POST", "/api/v2/chats/new")] = json_answer(body, status=status)
    with pytest.raises(QuotaExhausted) as caught:
        await transport.create_chat(model="m", chat_type="t2t", chat_mode="guest", token=None, project_id=None)
    assert caught.value.recovers_at is not None


async def test_stream_yields_text(upstream, transport):
    async def handler(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for part in ("data: {\"a\":", " 1}\n\n", "data: [DONE]\n\n"):
            await response.write(part.encode())
        return response

    upstream.routes[("POST", "/api/v2/chat/completions")] = handler
    text = "".join([c async for c in transport.stream("/api/v2/chat/completions?chat_id=c1", {"x": 1}, token="t")])
    assert text == 'data: {"a": 1}\n\ndata: [DONE]\n\n'
    req = upstream.last("/api/v2/chat/completions")
    assert req["query"] == {"chat_id": "c1"} and req["headers"]["Accept"] == "text/event-stream"


async def test_stream_utf8_split_across_writes(upstream, transport):
    data = "data: \"héllo\"\n\n".encode()
    cut = data.index(b"\xc3") + 1

    async def handler(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(data[:cut])
        await asyncio.sleep(0.01)
        await response.write(data[cut:])
        return response

    upstream.routes[("POST", "/s")] = handler
    assert "".join([c async for c in transport.stream("/s", {})]) == data.decode()


@pytest.mark.parametrize("status, content_type, text, exc", [
    (429, "text/plain", "slow down", RateLimited),
    (401, "application/json", "{}", AuthError),
    (200, "text/html", "<html>x</html>", WafBlocked),
    (403, "text/plain", "RGV587_ERROR::SM", WafBlocked),
    (400, "application/json", '{"detail": "bad"}', UpstreamRejected),
])
async def test_stream_status_errors_raise_before_first_chunk(upstream, transport, status, content_type, text, exc):
    upstream.routes[("POST", "/s")] = text_answer(text, status=status, content_type=content_type)
    with pytest.raises(exc):
        [c async for c in transport.stream("/s", {})]


async def test_stream_idle_timeout(upstream):
    async def handler(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b"data: 1\n\n")
        await asyncio.sleep(2)
        return response

    upstream.routes[("POST", "/s")] = handler
    t = HttpTransport(base_url=upstream.url(), waf_headers=fake_waf, idle_timeout=0.2)
    try:
        with pytest.raises(UpstreamTimeout):
            [c async for c in t.stream("/s", {})]
    finally:
        await t.close()


async def test_send_raw_has_no_qwen_headers(upstream, transport):
    upstream.routes[("PUT", "/oss/obj")] = text_answer("", status=200)
    response = await transport.send_raw("PUT", upstream.url() + "/oss/obj", headers={"x-oss-date": "d"}, body=b"abc")
    assert response.ok and response.status == 200
    req = upstream.last("/oss/obj")
    assert req["body"] == b"abc" and req["headers"]["x-oss-date"] == "d"
    assert "bx-ua" not in req["headers"] and "Authorization" not in req["headers"]


async def test_logged_in_is_always_false(transport):
    assert await transport.logged_in() is False


async def test_whose_login_is_asked_as_the_site_does_and_no_redirect_gets_the_token(upstream, transport, monkeypatch):
    async def elsewhere(_request):
        return web.Response(status=302, headers={"Location": upstream.url() + "/elsewhere"})

    url = upstream.url() + "/api/v2/auths/"
    monkeypatch.setattr(http_transport, "AUTHS_URL", url)
    upstream.routes[("GET", "/api/v2/auths/")] = elsewhere
    assert (await transport.fetch_json(url, method="GET", token="tok"))["status"] == 302
    headers = upstream.last("/api/v2/auths/")["headers"]
    assert headers["Authorization"] == "Bearer tok" and headers["x-request-origin"] == upstream.url()
    assert [r for r in upstream.requests if r["path"] == "/elsewhere"] == []


async def test_refresh_uses_the_cookie(upstream, transport):
    upstream.routes[("GET", "/auth/refresh")] = json_answer(
        {"success": True, "data": {"access_token": "new-a", "refresh_token": "same-r"}})
    assert await transport.refresh_tokens("same-r") == TokenPair("new-a", "same-r")
    headers = upstream.last("/auth/refresh")["headers"]
    assert headers["Cookie"] == "refresh_token=same-r" and "Authorization" not in headers
    assert headers["source"] == "web" and headers["Version"] == FE_VERSION


async def test_refresh_keeps_old_refresh_token_when_not_returned(upstream, transport):
    upstream.routes[("GET", "/auth/refresh")] = json_answer({"success": True, "data": {"access_token": "a2"}})
    assert await transport.refresh_tokens("r1") == TokenPair("a2", "r1")


async def test_refresh_refused_and_challenged(upstream, transport):
    upstream.routes[("GET", "/auth/refresh")] = json_answer({"success": False, "data": {"code": "x"}}, status=401)
    with pytest.raises(KeyExpired):
        await transport.refresh_tokens("r")
    upstream.routes[("GET", "/auth/refresh")] = text_answer("<html>_____tmd_____</html>", content_type="text/html")
    with pytest.raises(CaptchaRequired):
        await transport.refresh_tokens("r")


async def test_session_factory_and_close(upstream):
    import aiohttp

    made = []

    def factory():
        made.append(aiohttp.ClientSession())
        return made[-1]

    upstream.routes[("GET", "/api/y")] = json_answer({"success": True})
    t = HttpTransport(base_url=upstream.url(), waf_headers=fake_waf, session_factory=factory)
    await t.fetch_json("/api/y", method="GET")
    await t.fetch_json("/api/y", method="GET")
    assert len(made) == 1
    await t.close()
    await t.close()
    assert made[0].closed
