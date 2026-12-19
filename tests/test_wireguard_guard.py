"""Dual listener policy through create_app. ASGI supplies both socket addresses; no tunnel needed."""

from __future__ import annotations

import ipaddress

import httpx
import pytest

from qwen_proxy.client import QwenClient
from qwen_proxy.mcp.config import ServerEntry, self_reason
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.wireguard import interface, trusted
from test_fix_server_guard import fresh_state  # noqa: F401 (autouse fixture)
from test_integration_chat import FakeQwen, qwen_sse
from test_mcp_http import ACCEPT, INITIALIZE, MODELS

PORT = 18432
TUNNEL = "10.77.0.5/24"
PEER = "10.77.0.9"
HOST = f"10.77.0.5:{PORT}"
ROOT = f"http://{HOST}"
LOCAL = f"http://127.0.0.1:{PORT}"
PAGE = {"Origin": ROOT, "Sec-Fetch-Site": "same-origin"}


@pytest.mark.parametrize("value", [TUNNEL, "172.16.1.2/30", "172.31.255.254/31", "192.168.1.5/32"])
def test_literal_interface(value):
    assert interface(value) == ipaddress.IPv4Interface(value)


@pytest.mark.parametrize("value", [
    " ", "10.77.0.5", "10.77.0.5/23", "10.77.0.5/33", "10.77.0.5/024", "10.77.0.5/255.255.255.0",
    "10.77.0.0/24", "10.77.0.255/24", "192.168.1.4/30", "192.168.1.7/30", "10.77.0.5/24 ",
    "172.15.1.2/24", "172.32.1.2/24", "100.64.0.1/24", "169.254.1.2/24", "192.0.2.5/24", "8.8.8.8/32",
    "127.0.0.1/32", "0.0.0.0/32", "localhost/24", "::1/32", "fd00::5/32", "10.77.0.5:18432/24",
])
def test_not_a_private_host_and_explicit_narrow_prefix(value):
    with pytest.raises(ValueError):
        interface(value)


def scope():
    return {"type": "http", "scheme": "http", "method": "POST", "server": ("10.77.0.5", PORT),
            "client": (PEER, 34567), "headers": [(b"host", HOST.encode())]}


def test_trust_requires_a_real_matching_socket_and_loopback_primary():
    settings = Settings(port=PORT)
    assert settings.wireguard == "" and settings.allowed_hosts == settings.allowed_origins == ()
    assert interface("") is None and not trusted(scope(), settings)
    settings.wireguard = TUNNEL
    assert trusted(scope(), settings)
    for change in ({"server": None}, {"client": None}, {"headers": []}, {"scheme": "https"},
                   {"server": ("10.77.0.5", PORT + 1)}, {"server": ("127.0.0.1", PORT)},
                   {"client": ("::ffff:10.77.0.9", 9876)}, {"client": ("not-an-ip", 9876)}):
        assert not trusted(scope() | change, settings), change
    settings.wireguard = "10.77.0.5/30"
    assert not trusted(scope(), settings)
    settings.wireguard = "invalid"
    assert not trusted(scope(), settings)
    for host in ("0.0.0.0", "::", "192.168.1.1", "10.77.0.5", "my.localhost"):
        assert not trusted(scope(), Settings(host=host, port=PORT, wireguard=TUNNEL))


@pytest.fixture
def app():
    set_settings(Settings(port=PORT, wireguard=TUNNEL, browser=False, code_mode="off", update_check=False, chat_title=""))
    backend = QwenClient(FakeQwen(qwen_sse("hello"), json_routes=MODELS))
    return create_app(backend_factory=lambda: backend)


def client(app, root=ROOT, peer=PEER):
    transport = httpx.ASGITransport(app=app, client=(peer, 34567))
    return httpx.AsyncClient(transport=transport, base_url=root, trust_env=False)


@pytest.fixture
def port80(app):
    get_settings().port = 80

    async def listener(scope, receive, send):
        # HTTPX drops the default port from scope.server too; uvicorn reports the bound socket.
        scope["server"] = (scope["server"][0], 80)
        await app(scope, receive, send)

    return client(listener, "http://10.77.0.5")


async def test_http_default_port_on_the_dashboard_and_api(app, port80):
    async with app.router.lifespan_context(app), port80 as http:
        assert (await http.get("/ui")).status_code == 200
        assert (await http.get("/v1/models")).status_code == 200
        assert (await http.get("/ui", headers={"Host": "10.77.0.5:81"})).status_code == 403
        path = "/ui/api/chats/forget"
        data = {"ids": ["chat-0000-not-uuid"]}
        token = {"X-QP-Token": (await http.get("/ui/api/session")).json()["token"]}
        for headers in (token, {"Origin": "http://10.77.0.5"}, token | {"Origin": "http://10.77.0.5:81"},
                        token | {"Origin": "http://10.77.0.6"}, token | {"Origin": "https://10.77.0.5"}):
            assert (await http.post(path, headers=headers, json=data)).status_code == 403
        for host in ("10.77.0.5", "10.77.0.5:80"):
            for origin in ("http://10.77.0.5", "http://10.77.0.5:80"):
                headers = token | {"Host": host, "Origin": origin}
                assert (await http.post(path, headers=headers, json=data)).json() == {"forgotten": 0}


async def test_http_default_port_on_mcp(app, port80):
    pytest.importorskip("mcp")
    async with app.router.lifespan_context(app), port80 as http:
        for headers in (ACCEPT, ACCEPT | {"Origin": "http://10.77.0.5"}):
            assert (await http.post("/mcp", json=INITIALIZE, headers=headers)).status_code == 200


async def test_models_and_dashboard_keep_the_page_protections(app):
    async with app.router.lifespan_context(app), client(app) as http:
        assert (await http.get("/ui", headers={"Sec-Fetch-Site": "none"})).status_code == 200
        models = await http.get("/v1/models")
        assert "qwen-wire" in {m["id"] for m in models.json()["data"]}
        chat = await http.post("/v1/chat/completions", headers=PAGE,
                               json={"model": "qwen4-max", "messages": [{"role": "user", "content": "hi"}]})
        assert chat.json()["choices"][0]["message"]["content"] == "hello"
        session = await http.get("/ui/api/session", headers=PAGE)
        for response in (models, chat, session):
            assert response.status_code == 200 and "access-control-allow-origin" not in response.headers
        token = {"X-QP-Token": session.json()["token"]}
        path = "/ui/api/chats/forget"
        data = {"ids": ["chat-0000-not-uuid"]}
        for headers in (PAGE, token, token | {"Sec-Fetch-Site": "same-origin"}, PAGE | {"X-QP-Token": "wrong"}):
            assert (await http.post(path, headers=headers, json=data)).status_code == 403
        for headers in (PAGE, {"Origin": ROOT}):
            assert (await http.post(path, headers=headers | token, json=data)).json() == {"forgotten": 0}
        add = {"name": "me", "transport": "http", "url": ROOT + "/old/../m%63p/?key=private"}
        refused = await http.post("/ui/api/mcp", headers=PAGE | token, json=add)
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "mcp_self"


async def test_mcp_peer_and_local_handshakes_keep_callback_local(app, monkeypatch):
    pytest.importorskip("mcp")
    from qwen_proxy.mcp import server

    urls = []

    async def models(method, url, payload, *, timeout, allow_redirects):
        urls.append(url)
        return {"data": [{"id": "qwen-wire"}]}

    monkeypatch.setattr(server, "request_json", models)
    async with (app.router.lifespan_context(app), client(app) as http,
                client(app, LOCAL, "127.0.0.1") as local, client(app, LOCAL) as remote):
        for headers in (ACCEPT, ACCEPT | PAGE):
            response = await http.post("/mcp", json=INITIALIZE, headers=headers)
            assert response.status_code == 200 and "access-control-allow-origin" not in response.headers
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_qwen_models", "arguments": {}}}
        result = await http.post("/mcp", json=call, headers=ACCEPT)
        assert result.status_code == 200 and "qwen-wire" in result.text
        assert urls == [LOCAL + "/v1/models"]
        assert (await local.post("/mcp", json=INITIALIZE, headers=ACCEPT)).status_code == 200
        assert (await remote.post("/mcp", json=INITIALIZE, headers=ACCEPT)).status_code == 403


async def test_wildcards_cannot_authorize_the_wrong_socket_peer_or_host(app):
    settings = get_settings()
    settings.allowed_hosts = settings.allowed_origins = ("*",)
    async with app.router.lifespan_context(app):
        for peer in ("127.0.0.1", "10.77.1.9", "10.77.0.0", "10.77.0.255", "192.168.1.3"):
            async with client(app, peer=peer) as http:
                for path in ("/ui/api/session", "/v1/models", "/mcp"):
                    assert (await http.get(path)).status_code == 403, (peer, path)
        await check_hosts(app)


async def check_hosts(app):
    for root in (LOCAL, "http://10.77.0.6:18432", "http://10.77.0.5:18433"):
        async with client(app, root) as http:
            assert (await http.get("/health", headers={"Host": HOST})).status_code == 403
    async with client(app, LOCAL, "127.0.0.1") as http:
        assert (await http.get("/health", headers={"Host": HOST})).status_code == 403
        response = await http.get("/health", headers={"Origin": "https://example.invalid"})
        assert response.status_code == 200 and response.headers["access-control-allow-origin"] == "https://example.invalid"
    async with client(app) as http:
        for host in ("127.0.0.1:18432", "localhost:18432", "10.77.0.5", "10.77.0.5:18433", "box.lan:18432"):
            assert (await http.get("/ui", headers={"Host": host})).status_code == 403


async def test_no_forwarding_ambiguous_headers_or_cross_origin_even_with_wildcards(app):
    settings = get_settings()
    settings.allowed_hosts = settings.allowed_origins = ("*",)
    async with app.router.lifespan_context(app), client(app) as http:
        for headers in (
            {"Forwarded": "for=10.77.0.7"}, {"X-Real-IP": PEER}, {"X-Forwarded-For": PEER}, {"X-Forwarded-Host": HOST},
            {"X-Forwarded-Proto": "http"}, {"Origin": "null"}, {"Origin": ROOT + "/"}, {"Origin": "https://" + HOST},
            {"Origin": "http://10.77.0.5"}, {"Origin": LOCAL}, {"Origin": ROOT + "0"},
            {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
            {"Origin": ROOT, "Sec-Fetch-Site": "none"}, [("Host", HOST), ("Host", HOST)],
            [("Origin", ROOT), ("Origin", ROOT)], [("Sec-Fetch-Site", "same-origin"), ("Sec-Fetch-Site", "cross-site")],
        ):
            response = await http.get("/v1/models", headers=headers)
            assert response.status_code == 403 and "access-control-allow-origin" not in response.headers, headers
        preflight = await http.options("/v1/models", headers={"Origin": LOCAL, "Access-Control-Request-Method": "GET"})
        assert preflight.status_code == 403 and "access-control-allow-origin" not in preflight.headers
        same = await http.get("/v1/models", headers=PAGE)
        assert same.status_code == 200 and "access-control-allow-origin" not in same.headers


def test_recursion_only_for_this_instances_endpoints():
    settings = Settings(port=PORT)
    set_settings(settings)
    entry = ServerEntry("upstream", "http", url=ROOT + "/mcp")
    assert self_reason(entry) is None
    settings.wireguard = TUNNEL
    assert self_reason(entry)
    for url in (ROOT + "/other", ROOT.replace(".5:", ".6:") + "/mcp", "http://10.77.0.5:18433/mcp"):
        assert self_reason(ServerEntry("upstream", "http", url=url)) is None
