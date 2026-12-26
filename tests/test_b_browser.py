"""BrowserTransport against a fake Chrome: a real aiohttp DevTools HTTP + websocket server whose
tabs model the page helper (``__qpxCall``), the captcha DOM check and Fetch interception."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from qwen_proxy import browser as browser_mod
from qwen_proxy import captcha as captcha_mod
from qwen_proxy import cdp as cdp_mod
from qwen_proxy import notify, tab_state
from qwen_proxy.browser import REFRESH_URL, BrowserTransport
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import AUTHS_URL, TokenPair, Transport, completion_path, tts_path
from qwen_proxy.errors import (
    AuthError,
    CaptchaRequired,
    ConnectionLost,
    KeyExpired,
    RateLimited,
    UpstreamRejected,
    UpstreamTimeout,
    WafBlocked,
)
from qwen_proxy.settings import Settings

CHALLENGE = '<html><script>var _____tmd_____ = 1; // aliyun_waf_aa</script></html>'


@dataclass
class Resp:
    """What the fake page's fetch() answers. ``chunks`` are drained one per poll (None = nothing that tick)."""

    status: int = 200
    ct: str = "application/json"
    text: str = ""
    chunks: list[str | None] = field(default_factory=list)
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    err: str | None = None
    parked: bool = False      # no status until the tab's captcha is gone
    stall: bool = False       # after the chunks, never finishes
    on_start: Callable[[], Any] | None = None


@dataclass
class Live:
    args: dict
    resp: Resp | None
    pos: int = 0


class Conn:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.fetch: list | None = None


class FakeTab:
    def __init__(self, chrome: FakeChrome, tid: str, url: str) -> None:
        self.chrome = chrome
        self.id = tid
        self.url = url
        self.title = "Qwen Chat"
        self.token: str | None = "local-token"
        self.version: str | None = "0.3.99"
        self.captcha: str | None = None
        self.solve_after = 0
        self.conns: list[Conn] = []
        self.live: dict[str, Live] = {}
        self.started: list[dict] = []
        self.aborted: list[str] = []
        self.dropped: list[str] = []
        self.cookies: list[dict] = []
        self.navigations: list[str] = []
        self.mouse = 0
        self.scrolls: list[int] = []
        self.cdp_log: list[str] = []
        self.continues: list[dict] = []
        self.refresh_cookie: str | None = None
        self.unready = 0          # BAXIA_READY_JS answers ready=False this many times (-1 = never ready)
        self.load = 1000.5        # performance.timeOrigin of the current page load
        self.locale = "de-DE"
        self.offset = 60
        self.focuses = 0
        self.inputs: list[tuple[str, dict]] = []
        self.events: list[tuple] = []   # ("gate", ready) and ("start", url), in order
        self.hidden = False             # document.hidden / visibilityState
        self.has_focus = True
        self.input_s: float | None = 3.0
        self.window = "normal"           # Browser.getWindowForTarget bounds.windowState

    def tab_state(self) -> dict:
        return {"state": "hidden" if self.hidden else "visible", "hidden": self.hidden, "focus": self.has_focus,
                "input_s": self.input_s}

    def target(self) -> dict:
        port = self.chrome.port
        return {"id": self.id, "type": "page", "url": self.url, "title": self.title,
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/{self.id}"}

    async def kill(self) -> None:
        for conn in list(self.conns):
            await conn.ws.close()

    # -- Runtime.evaluate --------------------------------------------------------

    def evaluate(self, expression: str) -> Any:
        if "/*qpx*/" in expression:
            name, args = json.loads("[" + expression.split("/*qpx*/", 1)[1][:-1] + "]")
            return getattr(self, "op_" + name)(args)
        if expression == captcha_mod._VISIBLE_JS:
            current = self.captcha
            if current and self.solve_after:
                self.solve_after -= 1
                if self.solve_after == 0:
                    self.captcha = None
            return current
        if expression == "document.title":
            return self.title
        if expression == browser_mod.BAXIA_READY_JS:
            ready = self.unready == 0
            if self.unready > 0:
                self.unready -= 1
            self.events.append(("gate", ready))
            return {"page": self.load, "ready": ready, "tab": self.tab_state()}
        if expression == tab_state.TAB_JS:
            return self.tab_state()
        if expression == browser_mod.PAGE_ENV_JS:
            return {"locale": self.locale, "offset": self.offset}
        if expression == browser_mod.FOCUS_JS:
            self.focuses += 1
            return True
        raise ValueError(f"fake page cannot run: {expression[:80]}")

    def op_ready(self, a): return True
    def op_logged_in(self, a): return bool(self.token)
    def op_token(self, a): return self.token
    def op_login_tag(self, a): return f"tag-{hash(self.token)}" if self.token else None
    def op_version(self, a): return self.version

    def op_set_token(self, a):
        self.token = a["token"]
        return True

    def op_scroll(self, a):
        self.scrolls.append(a["dy"])
        return True

    def op_start(self, a):
        same = not a.get("owner_tag") or a["owner_tag"] == self.op_login_tag({})
        if a.get("require_owner") and not same:
            return False
        self.started.append(a)
        self.events.append(("start", a["url"]))
        if REFRESH_URL in a["url"]:
            self.live[a["id"]] = Live(a, None)
            asyncio.get_running_loop().create_task(self._pause_refresh(a))
            return True
        resp = self.chrome.respond(self, a)
        self.live[a["id"]] = Live(a, resp)
        if resp.on_start:
            asyncio.get_running_loop().create_task(resp.on_start())
        return same

    def _blocked(self, live: Live) -> bool:
        return live.resp is None or (live.resp.parked and self.captcha is not None)

    def op_poll(self, a):
        live = self.live.get(a["id"])
        if live is None:
            return None
        if self._blocked(live):
            return {"done": False, "status": 0}
        r = live.resp
        return {"done": True, "status": r.status, "ct": r.ct, "text": r.text, "err": r.err,
                "headers": r.headers, "body": base64.b64encode(r.body).decode()}

    def op_drain(self, a):
        live = self.live.get(a["id"])
        if live is None:
            return None
        if self._blocked(live):
            return {"done": False, "status": 0, "ct": "", "err": None, "chunk": ""}
        r = live.resp
        chunk = ""
        if live.pos < len(r.chunks):
            chunk = r.chunks[live.pos] or ""
            live.pos += 1
        done = live.pos >= len(r.chunks) and not r.stall
        return {"done": done, "status": r.status, "ct": r.ct, "err": r.err if done else None, "chunk": chunk}

    def op_abort(self, a):
        self.aborted.append(a["id"])
        self.live.pop(a["id"], None)
        return True

    def op_drop(self, a):
        self.dropped.append(a["id"])
        self.live.pop(a["id"], None)
        return True

    # -- Fetch interception (refresh) ------------------------------------------

    async def _pause_refresh(self, a: dict) -> None:
        intercepting = [c for c in self.conns if c.fetch]
        headers = {"source": "web", "Cookie": "token=page-cookie; refresh_token=page-refresh"}
        for conn in intercepting:
            await conn.ws.send_str(json.dumps({"method": "Fetch.requestPaused", "params": {
                "requestId": "other-1", "request": {"url": "https://chat.qwen.ai/static/x.js", "method": "GET", "headers": {}}}}))
            await conn.ws.send_str(json.dumps({"method": "Fetch.requestPaused", "params": {
                "requestId": "refresh-1", "request": {"url": a["url"], "method": "GET", "headers": headers}}}))
        if not intercepting:
            self.live[a["id"]].resp = Resp(status=200, text=json.dumps({"success": False}))

    def continue_request(self, params: dict) -> None:
        self.continues.append(params)
        if params["requestId"] != "refresh-1":
            return
        cookie = next(h["value"] for h in params["headers"] if h["name"].lower() == "cookie")
        self.refresh_cookie = cookie
        live = next(lv for lv in self.live.values() if lv.resp is None)
        live.resp = self.chrome.refresh_answer(cookie)

    # -- CDP dispatch --------------------------------------------------------------

    def command(self, conn: Conn, method: str, params: dict) -> dict:
        self.cdp_log.append(method)
        if method == "Runtime.evaluate":
            try:
                value = self.evaluate(params["expression"])
            except Exception as exc:  # a JS exception
                return {"result": {"type": "object"}, "exceptionDetails": {"text": "Uncaught", "exception": {"description": str(exc)}}}
            return {"result": {"type": "object", "value": value}}
        if method == "Page.navigate":
            self.url = params["url"]
            self.navigations.append(params["url"])
        elif method == "Network.setCookie":
            self.cookies.append(params)
        elif method == "Input.dispatchMouseEvent":
            self.mouse += 1
        if method.startswith("Input."):
            self.inputs.append((method, params))
        elif method == "Fetch.enable":
            conn.fetch = params.get("patterns")
        elif method == "Fetch.disable":
            conn.fetch = None
        elif method == "Fetch.continueRequest":
            self.continue_request(params)
        elif method == "Browser.getWindowForTarget":
            return {"windowId": 7, "bounds": {"windowState": self.window}}
        return {}


class FakeChrome:
    """A fake Chrome DevTools endpoint. ``alive=False`` makes it look like Chrome is not running."""

    def __init__(self) -> None:
        self.tabs: dict[str, FakeTab] = {}
        self.alive = True
        self.server: TestServer | None = None
        self.next_id = 0
        self.routes: dict[str, Callable[[dict], Resp] | Resp] = {}
        self.good_refresh = "good-refresh"
        self.refresh_challenge = False
        self.new_tabs = 0

    @property
    def port(self) -> int:
        assert self.server is not None
        return self.server.port

    def add_tab(self, url: str) -> FakeTab:
        self.next_id += 1
        tab = FakeTab(self, f"T{self.next_id}", url)
        self.tabs[tab.id] = tab
        return tab

    def tab(self) -> FakeTab:
        return next(t for t in self.tabs.values() if "chat.qwen.ai" in t.url)

    def respond(self, tab: FakeTab, args: dict) -> Resp:
        route = self.routes.get(args["url"].split("?", 1)[0].replace("https://chat.qwen.ai", ""))
        if route is None:
            return Resp(status=404, ct="text/plain", text="not found")
        return route(args) if callable(route) else route

    def refresh_answer(self, cookie: str) -> Resp:
        if self.refresh_challenge:
            return Resp(status=200, ct="text/html", text=CHALLENGE)
        if cookie == f"refresh_token={self.good_refresh}":
            return Resp(text=json.dumps({"success": True, "data": {"access_token": "new-access", "refresh_token": self.good_refresh}}))
        return Resp(status=401, text=json.dumps({"success": False, "data": {"code": "Unauthorized"}}))

    async def crash(self) -> None:
        """Chrome went away: every socket drops, every tab is gone, the port stops answering."""
        self.alive = False
        for tab in list(self.tabs.values()):
            await tab.kill()
        self.tabs.clear()

    # -- HTTP/ws handlers ------------------------------------------------------------

    async def version(self, request):
        if not self.alive:
            return web.Response(status=503)
        return web.json_response({"Browser": "FakeChrome/1.0"})

    async def list_targets(self, request):
        if not self.alive:
            return web.Response(status=503)
        return web.json_response([t.target() for t in self.tabs.values()])

    async def new_target(self, request):
        if request.method != "PUT":
            return web.Response(status=405)
        self.new_tabs += 1
        return web.json_response(self.add_tab("about:blank").target())

    async def socket(self, request):
        tab = self.tabs.get(request.match_info["tid"])
        if tab is None or not self.alive:
            return web.Response(status=404)
        ws = web.WebSocketResponse(max_msg_size=0)
        await ws.prepare(request)
        conn = Conn(ws)
        tab.conns.append(conn)
        try:
            async for msg in ws:
                data = json.loads(msg.data)
                result = tab.command(conn, data["method"], data.get("params") or {})
                if result is not None:  # None: the page hangs
                    await ws.send_str(json.dumps({"id": data["id"], "result": result}))
        finally:
            tab.conns.remove(conn)
        return ws

    async def __aenter__(self) -> FakeChrome:
        app = web.Application()
        app.router.add_get("/json/version", self.version)
        app.router.add_get("/json/list", self.list_targets)
        app.router.add_route("*", "/json/new", self.new_target)
        app.router.add_get("/devtools/page/{tid}", self.socket)
        self.server = TestServer(app, host="127.0.0.1", port=0)
        await self.server.start_server()
        return self

    async def __aexit__(self, *exc) -> None:
        for tab in list(self.tabs.values()):
            await tab.kill()
        assert self.server is not None
        await self.server.close()


def fast(transport: BrowserTransport) -> BrowserTransport:
    for name, value in {
        "_JSON_TICK": 0.001, "_STREAM_TICK": 0.001, "_WARMUP_PAUSE": 0, "_IDLE_SECONDS": 0.2,
        "_IDLE_AFTER_SOLVE": 0.1, "_CAPTCHA_EVERY": 2, "_JSON_TIMEOUT": 2.0, "_REFRESH_TIMEOUT": 2.0,
        "_SLOW_FOR": 0.0,
    }.items():
        setattr(transport, name, value)
    return transport


@pytest.fixture(autouse=True)
def quiet_captcha(monkeypatch):
    monkeypatch.setattr(captcha_mod, "_POLL", 0.001)
    notify.set_sound(False)
    notify.set_focus(False)
    yield
    notify.set_sound(None)
    notify.set_focus(None)


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def transport(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


def sse(*items: dict) -> list[str]:
    return [f"data: {json.dumps(i)}\n\n" for i in items]


# -- connection, page setup ----------------------------------------------------------------


async def test_is_a_transport_and_reads_fe_version_from_existing_tab(chrome, transport):
    assert isinstance(transport, Transport) and transport.kind == "browser"
    await transport.start()
    tab = chrome.tab()
    assert tab.navigations == [] and tab.mouse == 0     # an existing tab is used as is
    assert transport.fe_version == "0.3.99"
    await transport.start()                             # idempotent
    assert chrome.new_tabs == 0


async def test_version_falls_back_when_page_has_none(chrome, transport):
    chrome.tab().version = None
    await transport.start()
    assert transport.fe_version == browser_mod._FE_VERSION


async def test_new_tab_gets_age_cookie_navigation_and_warm_up():
    async with FakeChrome() as chrome:
        t = fast(BrowserTransport(Settings(), port=chrome.port))
        try:
            await t.start()
            tab = chrome.tab()
            assert chrome.new_tabs == 1
            assert tab.navigations == ["https://chat.qwen.ai/"]
            assert tab.cookies[0]["name"] == "qwen_age_verification" and tab.cookies[0]["value"] == "passed"
            assert tab.cookies[0]["domain"] == ".qwen.ai"
            assert tab.mouse == 10 and tab.scrolls == [260, -260]
        finally:
            await t.close()


# -- fetch_json --------------------------------------------------------------------


async def test_fetch_json_runs_in_page_with_qwen_headers(chrome, transport):
    chrome.routes["/api/v2/projects/"] = Resp(text=json.dumps({"success": True, "data": [1]}))
    out = await transport.fetch_json("/api/v2/projects/", {"name": "x"}, token="tok")
    assert out == {"success": True, "data": [1]}
    args = chrome.tab().started[-1]
    assert args["url"] == "https://chat.qwen.ai/api/v2/projects/" and args["method"] == "POST"
    assert json.loads(args["body"]) == {"name": "x"}
    headers = dict(args["headers"])
    assert headers.pop("X-Request-Id") and headers.pop("Timezone")      # per send: tests/test_fewer_challenges.py
    assert headers == {"content-type": "application/json", "source": "web", "version": "0.3.99",
                       "Accept": "application/json", "Accept-Language": "de-DE,de;q=0.9", "Authorization": "Bearer tok"}
    assert args["local_token"] is False
    assert chrome.tab().dropped == [args["id"]] and chrome.tab().live == {}


async def test_fetch_json_without_token_uses_page_login_and_get_has_no_body(chrome, transport):
    chrome.routes["/api/v2/x"] = Resp(text='{"id": "u"}')
    assert await transport.fetch_json("/api/v2/x", {"ignored": 1}, method="GET") == {"id": "u"}
    args = chrome.tab().started[-1]
    assert args["local_token"] is True and "Authorization" not in args["headers"] and "body" not in args


async def test_whose_api_key_it_is_is_asked_as_the_site_does_and_no_redirect_gets_the_token(chrome, transport):
    chrome.routes[AUTHS_URL] = Resp(text='{"success": true, "data": {"id": "u", "email": "a@b"}}')
    assert await QwenClient(transport).logged_in("tok") is True
    args = chrome.tab().started[-1]
    assert args["url"] == "https://auth.qwen.ai/api/v2/auths/" and args["redirect"] == "error" and args["local_token"] is False
    headers = args["headers"]
    assert headers["Authorization"] == "Bearer tok" and headers["x-request-origin"] == "https://chat.qwen.ai"
    assert headers["source"] == "web" and headers["version"] and headers["X-Request-Id"] and headers["Timezone"]


async def test_fetch_json_non_200_is_returned_as_failure_dict(chrome, transport):
    chrome.routes["/api/v2/x"] = Resp(status=500, ct="text/plain", text="boom")
    assert await transport.fetch_json("/api/v2/x") == {"success": False, "status": 500, "raw": "boom"}


async def test_fetch_json_html_200_is_waf_blocked(chrome, transport):
    chrome.routes["/api/v2/x"] = Resp(ct="text/html", text="<html>nope</html>")
    with pytest.raises(WafBlocked):
        await transport.fetch_json("/api/v2/x")


async def test_fetch_json_challenge_waits_for_human_and_retries_once(chrome, transport):
    tab = chrome.tab()
    answers = iter([Resp(ct="text/html", text=CHALLENGE), Resp(text='{"success": true}')])

    def route(args):
        tab.captcha, tab.solve_after = "slider", 2
        return next(answers)

    chrome.routes["/api/v2/x"] = route
    assert await transport.fetch_json("/api/v2/x") == {"success": True}
    assert len(tab.started) == 2
    assert captcha_mod.CAPTCHA.snapshot()["last_outcome"] == "solved"


async def test_fetch_json_challenged_twice_is_waf_blocked(chrome, transport):
    tab = chrome.tab()

    def route(args):
        tab.captcha, tab.solve_after = "puzzle", 1
        return Resp(ct="text/html", text=CHALLENGE)

    chrome.routes["/api/v2/x"] = route
    with pytest.raises(WafBlocked):
        await transport.fetch_json("/api/v2/x")
    assert len(tab.started) == 2


async def test_headless_challenge_fails_fast(chrome):
    t = fast(BrowserTransport(Settings(browser_headless=True), port=chrome.port))
    chrome.routes["/api/v2/x"] = Resp(ct="text/html", text=CHALLENGE)
    try:
        with pytest.raises(CaptchaRequired, match="headless"):
            await t.fetch_json("/api/v2/x")
    finally:
        await t.close()


async def test_captcha_while_polling_is_waited_for(chrome, transport):
    tab = chrome.tab()
    tab.captcha, tab.solve_after = "puzzle", 3                 # (a "block" is a hard block: test_hidden_tab.py)
    chrome.routes["/api/v2/x"] = Resp(text='{"ok": 1}', parked=True)
    assert await transport.fetch_json("/api/v2/x") == {"ok": 1}
    assert len(tab.started) == 1


# -- create_chat -----------------------------------------------------------------------


async def test_create_chat_body_and_id(chrome, transport):
    seen = {}

    def route(args):
        seen.update(json.loads(args["body"]))
        return Resp(text=json.dumps({"success": True, "data": {"id": "chat-0009"}}))

    chrome.routes["/api/v2/chats/new"] = route
    chat = await transport.create_chat(model="qwen4-max", chat_type="t2t", chat_mode="normal", token="t", project_id=None)
    assert chat == "chat-0009"
    assert seen["models"] == ["qwen4-max"] and seen["project_id"] == "" and seen["chatId"] == ""
    assert seen["chat_type"] == "t2t" and seen["chat_mode"] == "normal" and isinstance(seen["timestamp"], int)


@pytest.mark.parametrize(("resp", "exc"), [
    (Resp(text='{"success": false, "data": {"code": "unauthorized"}}'), AuthError),
    (Resp(status=401, text="denied"), AuthError),
    (Resp(status=429, text="slow"), RateLimited),
    (Resp(text='{"success": false, "data": {"code": "Bad_Request", "details": "bad model"}}'), UpstreamRejected),
])
async def test_create_chat_failures_raise(chrome, transport, resp, exc):
    chrome.routes["/api/v2/chats/new"] = resp
    with pytest.raises(exc):
        await transport.create_chat(model="m", chat_type="t2t", chat_mode="guest", token=None, project_id="p")


# -- stream ----------------------------------------------------------------------------


async def collect(it) -> str:
    return "".join([c async for c in it])


async def test_stream_yields_body_text_and_cleans_up(chrome, transport):
    chunks = sse({"a": 1}, {"b": 2}) + [None, "data: [DONE]\n\n"]
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=chunks)
    text = await collect(transport.stream(completion_path("chat-0001"), {"x": 1}, token="tok"))
    assert text == "".join(c for c in chunks if c)
    tab = chrome.tab()
    assert tab.started[-1]["mode"] == "stream" and tab.started[-1]["url"].endswith("?chat_id=chat-0001")
    assert tab.dropped == [tab.started[-1]["id"]] and tab.aborted == []


async def test_stream_serves_tts_path_too(chrome, transport):
    chrome.routes["/api/v2/tts/completions"] = Resp(ct="text/event-stream", chunks=sse({"tts": "AAA="}))
    assert "AAA=" in await collect(transport.stream(tts_path("chat-0001"), {}))


@pytest.mark.parametrize(("resp", "exc"), [
    (Resp(status=429, text="too many"), RateLimited),
    (Resp(status=401, text="who"), AuthError),
    (Resp(status=502, ct="text/html", text="<html>gateway</html>"), WafBlocked),
    (Resp(status=400, text='{"error": "bad"}'), UpstreamRejected),
])
async def test_stream_error_status_raises_before_first_chunk(chrome, transport, resp, exc):
    resp.chunks = [resp.text]
    chrome.routes["/api/v2/chat/completions"] = resp
    got = []
    with pytest.raises(exc):
        async for c in transport.stream(completion_path("chat-0001"), {}):
            got.append(c)
    assert got == []


async def test_stream_challenge_is_solved_then_resent_once(chrome, transport):
    tab = chrome.tab()
    answers = iter([
        Resp(status=200, ct="text/html", chunks=[CHALLENGE]),
        Resp(ct="text/event-stream", chunks=sse({"ok": 1})),
    ])

    def route(args):
        tab.captcha, tab.solve_after = "slider", 2
        return next(answers)

    chrome.routes["/api/v2/chat/completions"] = route
    text = await collect(transport.stream(completion_path("chat-0001"), {"m": 1}))
    assert '"ok": 1' in text and CHALLENGE not in text
    assert len(tab.started) == 2 and tab.aborted == [tab.started[0]["id"]]


async def test_stream_challenged_again_after_solve_is_not_resent_twice(chrome, transport):
    tab = chrome.tab()

    def route(args):
        tab.captcha, tab.solve_after = "slider", 1
        return Resp(status=200, ct="text/html", chunks=[CHALLENGE])

    chrome.routes["/api/v2/chat/completions"] = route
    with pytest.raises(WafBlocked):
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert len(tab.started) == 2


async def test_stream_parked_behind_captcha_is_never_resent(chrome, transport):
    tab = chrome.tab()
    tab.captcha, tab.solve_after = "puzzle", 3
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"late": 1}), parked=True)
    text = await collect(transport.stream(completion_path("chat-0001"), {}))
    assert '"late": 1' in text
    assert len(tab.started) == 1


async def test_stream_parked_then_silent_times_out_after_solve_without_resend(chrome, transport):
    tab = chrome.tab()
    tab.captcha, tab.solve_after = "puzzle", 1
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=[], parked=True, stall=True)
    with pytest.raises(UpstreamTimeout):
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert len(tab.started) == 1 and tab.aborted == [tab.started[0]["id"]]


async def test_stream_idle_limit_raises_timeout_and_aborts(chrome, transport):
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}), stall=True)
    got = []
    with pytest.raises(UpstreamTimeout):
        async for c in transport.stream(completion_path("chat-0001"), {}):
            got.append(c)
    assert got and chrome.tab().aborted == [chrome.tab().started[0]["id"]]


async def test_closing_stream_early_aborts_page_fetch(chrome, transport):
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}, {"b": 2}), stall=True)
    it = transport.stream(completion_path("chat-0001"), {})
    first = await it.__anext__()
    assert '"a": 1' in first
    await it.aclose()
    tab = chrome.tab()
    assert tab.aborted == [tab.started[0]["id"]] and tab.live == {}


async def test_stream_network_error_mid_body_raises(chrome, transport):
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"a": 1}), err="network error")
    with pytest.raises(ConnectionLost):
        await collect(transport.stream(completion_path("chat-0001"), {}))


# -- send_raw --------------------------------------------------------------------------


async def test_send_raw_puts_bytes_in_page_without_qwen_auth(chrome, transport):
    seen = {}

    def route(args):
        seen.update(args)
        return Resp(status=200, ct="application/xml", body=b"\x00etag\xff", headers={"etag": "abc"})

    url = "https://bucket.oss-ap-southeast-1.aliyuncs.com/u/file.png"
    chrome.routes[url] = route
    resp = await transport.send_raw("PUT", url, headers={"x-oss-date": "d"}, body=b"\x89PNG\x00")
    assert resp.status == 200 and resp.ok and resp.body == b"\x00etag\xff" and resp.headers["etag"] == "abc"
    assert seen["method"] == "PUT" and seen["credentials"] == "omit" and seen["local_token"] is False
    assert seen["headers"] == {"x-oss-date": "d"}
    assert base64.b64decode(seen["body_b64"]) == b"\x89PNG\x00"


# -- self-healing -----------------------------------------------------------------------


async def test_logged_in_reads_local_storage(chrome, transport):
    assert await transport.logged_in() is True
    chrome.tab().token = None
    assert await transport.logged_in() is False


async def test_reconnects_after_tab_closed(chrome, transport):
    assert await transport.logged_in()
    old = chrome.tab()
    await old.kill()
    del chrome.tabs[old.id]
    await asyncio.sleep(0.05)
    assert await transport.logged_in() is True          # reconnected to a new tab
    assert chrome.new_tabs == 1 and chrome.tab().navigations == ["https://chat.qwen.ai/"]


async def test_safe_get_is_retried_once_when_the_socket_dies_mid_call(chrome, transport):
    await transport.start()
    calls = []

    def route(args):
        calls.append(args)
        if len(calls) == 1:
            return Resp(text="{}", parked=True, on_start=chrome.tab().kill)
        chrome.tab().captcha = None
        return Resp(text='{"data": []}')

    chrome.tab().captcha = "slider"      # parks the first request so the kill lands mid-poll
    chrome.routes["/api/v2/models/"] = route
    assert await transport.fetch_json("/api/v2/models/", method="GET") == {"data": []}
    assert len(calls) == 2


async def test_post_is_not_retried_after_connection_loss(chrome, transport):
    await transport.start()
    tab = chrome.tab()
    tab.captcha = "slider"
    chrome.routes["/api/v2/chats/new"] = Resp(text="{}", parked=True, on_start=tab.kill)
    with pytest.raises(ConnectionLost):
        await transport.fetch_json("/api/v2/chats/new", {"a": 1})
    assert len(tab.started) == 1
    tab.captcha = None
    assert await transport.logged_in() is True           # the next call reconnects


async def test_stream_is_not_resent_after_connection_loss(chrome, transport):
    await transport.start()
    tab = chrome.tab()
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=[None] * 5, stall=True, on_start=tab.kill)
    with pytest.raises(ConnectionLost):
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert len(tab.started) == 1


async def test_chrome_restart_relaunches_with_qwen_profile(chrome, monkeypatch):
    launches = []

    class Proc:
        terminated = False

        def terminate(self):
            Proc.terminated = True

        def wait(self, timeout=None):
            return 0

    async def fake_launch(*, port, profile, headless, executable):
        launches.append({"port": port, "profile": profile, "headless": headless, "executable": executable})
        chrome.alive = True
        chrome.add_tab("https://chat.qwen.ai/")
        return Proc()

    monkeypatch.setattr(cdp_mod, "launch_chrome", fake_launch)
    t = fast(BrowserTransport(port=chrome.port))       # settings read at use time: the default profile
    try:
        assert await t.logged_in()
        await chrome.crash()
        await asyncio.sleep(0.05)
        assert await t.logged_in()
        assert launches == [{"port": chrome.port, "profile": Path.home() / ".qwen" / "browser-profile",
                             "headless": False, "executable": None}]
    finally:
        await t.close()
    assert Proc.terminated                              # the Chrome we launched is stopped on close


# -- token refresh through the page --------------------------------------------------------


async def test_refresh_injects_our_cookie_on_a_second_session_and_cleans_up(chrome, transport):
    await transport.start()
    tab = chrome.tab()
    pair = await transport.refresh_tokens("good-refresh")
    assert pair == TokenPair("new-access", "good-refresh")
    assert tab.refresh_cookie == "refresh_token=good-refresh"   # the page's cookies were replaced, not merged
    refresh = next(c for c in tab.continues if c["requestId"] == "refresh-1")
    names = [h["name"] for h in refresh["headers"]]
    assert names.count("Cookie") == 1 and "source" in names
    other = next(c for c in tab.continues if c["requestId"] == "other-1")
    assert "headers" not in other                                # unrelated requests continue untouched
    started = tab.started[-1]
    assert f"{REFRESH_URL}?qwen_proxy_refresh=" in started["url"]
    assert started["credentials"] == "omit" and started["refresh"] is True
    assert tab.dropped[-1] == started["id"] and tab.live == {}
    assert "Fetch.disable" in tab.cdp_log
    await asyncio.sleep(0.05)
    assert len(tab.conns) == 1                                   # the refresh session is closed


async def test_refresh_refused_is_key_expired_and_still_cleans_up(chrome, transport):
    await transport.start()
    tab = chrome.tab()
    with pytest.raises(KeyExpired, match="bookmarklet"):
        await transport.refresh_tokens("stale")
    assert tab.live == {} and "Fetch.disable" in tab.cdp_log


async def test_refresh_challenge_is_captcha_required(chrome, transport):
    chrome.refresh_challenge = True
    with pytest.raises(CaptchaRequired):
        await transport.refresh_tokens("good-refresh")


async def test_concurrent_refreshes_are_serialised(chrome, transport):
    pairs = await asyncio.gather(*(transport.refresh_tokens("good-refresh") for _ in range(3)))
    assert all(p.access == "new-access" for p in pairs)


async def test_close_is_idempotent(chrome, transport):
    await transport.start()
    await transport.close()
    await transport.close()
